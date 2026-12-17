# Copyright 2026 gRPC authors.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
import threading
import unittest
from unittest import mock

from absl.testing import absltest

from framework import xds_k8s_flags
from framework.xds_k8s_testcase import IsolatedXdsKubernetesTestCase
from framework.xds_k8s_testcase import RegularXdsKubernetesTestCase


class ParseClientImagesTest(absltest.TestCase):
    """Unit tests for xds_k8s_flags.parse_client_images."""

    def test_parses_multiple_entries_preserving_order(self):
        parsed = xds_k8s_flags.parse_client_images(
            [
                "cpp=us-docker.pkg.dev/proj/cpp-client:master",
                " Java = us-docker.pkg.dev/proj/java-client:master ",
                "go=us-docker.pkg.dev/proj/go-client:master",
            ]
        )
        self.assertEqual(
            list(parsed.items()),
            [
                ("cpp", "us-docker.pkg.dev/proj/cpp-client:master"),
                ("java", "us-docker.pkg.dev/proj/java-client:master"),
                ("go", "us-docker.pkg.dev/proj/go-client:master"),
            ],
        )

    def test_falls_back_to_single_client_image(self):
        parsed = xds_k8s_flags.parse_client_images(
            [], fallback_client_image="us-docker.pkg.dev/proj/cpp-client:master"
        )
        self.assertEqual(
            parsed, {"default": "us-docker.pkg.dev/proj/cpp-client:master"}
        )

    def test_empty_when_no_images(self):
        self.assertEqual(xds_k8s_flags.parse_client_images([]), {})

    def test_invalid_entries_raise_value_error(self):
        for bad in (
            ["no-equals-sign"],
            ["=missing-lang"],
            ["cpp="],
            ["cpp=img1", "CPP=img2"],
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    xds_k8s_flags.parse_client_images(bad)


class MultiClientFanOutTest(absltest.TestCase):
    """Unit tests for multi-client start, check, and cleanup orchestration."""

    def test_start_test_clients_single_client(self):
        test_case = mock.create_autospec(
            RegularXdsKubernetesTestCase, instance=True
        )
        runner = mock.Mock(name="default_runner")
        client = mock.Mock(name="default_client")
        test_case.client_runners = {"default": runner}
        test_case._start_test_client.return_value = client

        mock_server = mock.Mock()
        mock_server.xds_uri = "xds:///test-server:8080"

        started = RegularXdsKubernetesTestCase.startTestClients(
            test_case, mock_server
        )

        self.assertEqual(started, {"default": client})
        test_case._start_test_client.assert_called_once_with(
            "xds:///test-server:8080", client_runner=runner
        )

    def test_start_test_clients_parallel_fan_out(self):
        test_case = mock.create_autospec(
            RegularXdsKubernetesTestCase, instance=True
        )
        runners = {
            "cpp": mock.Mock(name="cpp_runner"),
            "java": mock.Mock(name="java_runner"),
            "go": mock.Mock(name="go_runner"),
        }
        clients_by_runner = {
            runners["cpp"]: mock.Mock(name="cpp_client"),
            runners["java"]: mock.Mock(name="java_client"),
            runners["go"]: mock.Mock(name="go_client"),
        }
        test_case.client_runners = runners

        barrier = threading.Barrier(3, timeout=5)

        def _fake_start(server_target, *, client_runner=None, **kwargs):
            del server_target, kwargs
            barrier.wait()
            return clients_by_runner[client_runner]

        test_case._start_test_client.side_effect = _fake_start
        mock_server = mock.Mock()
        mock_server.xds_uri = "xds:///test-server:8080"

        started = RegularXdsKubernetesTestCase.startTestClients(
            test_case, mock_server
        )

        self.assertEqual(
            started,
            {
                "cpp": clients_by_runner[runners["cpp"]],
                "java": clients_by_runner[runners["java"]],
                "go": clients_by_runner[runners["go"]],
            },
        )
        self.assertEqual(test_case._start_test_client.call_count, 3)

    def test_for_each_client_isolates_per_language_failures(self):
        cpp_client = mock.Mock(name="cpp_client")
        java_client = mock.Mock(name="java_client")
        go_client = mock.Mock(name="go_client")
        visited = []
        lock = threading.Lock()

        def _check(client):
            with lock:
                visited.append(client)
            if client is java_client:
                raise AssertionError("java failed")
            if client is go_client:
                raise RuntimeError("go crashed")

        result = unittest.TestResult()

        class _SubtestRunner(RegularXdsKubernetesTestCase):
            @classmethod
            def setUpClass(cls):
                pass

            def setUp(self):
                pass

            def tearDown(self):
                pass

            def test_multi(self):
                self.forEachClient(
                    {
                        "cpp": cpp_client,
                        "java": java_client,
                        "go": go_client,
                    },
                    "check_rpcs",
                    _check,
                )

        suite = unittest.TestSuite([_SubtestRunner("test_multi")])
        suite.run(result)

        self.assertCountEqual(visited, [cpp_client, java_client, go_client])
        self.assertEqual(len(result.failures), 1)
        failure_text = result.failures[0][1]
        self.assertIn("2/3 client(s)", failure_text)
        self.assertIn("java: AssertionError: java failed", failure_text)
        self.assertIn("go: RuntimeError: go crashed", failure_text)

    def test_cleanup_cleans_all_client_runners(self):
        test_case = mock.create_autospec(
            IsolatedXdsKubernetesTestCase, instance=True
        )
        test_case.force_cleanup = True
        test_case.td = mock.Mock()
        test_case.server_runner = mock.Mock()
        cpp_runner = mock.Mock(name="cpp_runner")
        java_runner = mock.Mock(name="java_runner")
        test_case.client_runners = {"cpp": cpp_runner, "java": java_runner}

        IsolatedXdsKubernetesTestCase.cleanup(test_case)

        test_case.td.cleanup.assert_called_once_with(force=True)
        cpp_runner.cleanup.assert_called_once_with(
            force=True, force_namespace=True
        )
        java_runner.cleanup.assert_called_once_with(
            force=True, force_namespace=True
        )
        test_case.server_runner.cleanup.assert_called_once_with(
            force=True, force_namespace=True
        )


if __name__ == "__main__":
    absltest.main()
