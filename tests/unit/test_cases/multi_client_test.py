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
import pathlib
import tempfile
import threading
import time
from unittest import mock
import xml.etree.ElementTree as ET

from absl.testing import absltest

from framework import xds_k8s_flags
from framework.xds_k8s_testcase import IsolatedXdsKubernetesTestCase
from framework.xds_k8s_testcase import RegularXdsKubernetesTestCase
from framework.xds_k8s_testcase import SecurityXdsKubernetesTestCase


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
    """Unit tests for multi-client start, check, XML reporting, and cleanup."""

    def test_start_test_clients_single_client(self):
        test_case = mock.create_autospec(
            RegularXdsKubernetesTestCase, instance=True
        )
        test_case.multi_client_mode = False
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

    def test_start_test_clients_parallel_and_isolates_startup_failure(self):
        test_case = mock.create_autospec(
            RegularXdsKubernetesTestCase, instance=True
        )
        test_case.multi_client_mode = True
        test_case._multi_client_results = {
            "cpp": {"steps": [], "errors": []},
            "java": {"steps": [], "errors": []},
            "go": {"steps": [], "errors": []},
        }
        test_case._record_client_pass.side_effect = (
            lambda lang, step: RegularXdsKubernetesTestCase._record_client_pass(
                test_case, lang, step
            )
        )
        test_case._record_client_error.side_effect = (
            lambda lang, step, exc: RegularXdsKubernetesTestCase._record_client_error(
                test_case, lang, step, exc
            )
        )
        runners = {
            "cpp": mock.Mock(name="cpp_runner"),
            "java": mock.Mock(name="java_runner"),
            "go": mock.Mock(name="go_runner"),
        }
        clients_by_runner = {
            runners["cpp"]: mock.Mock(name="cpp_client"),
            runners["go"]: mock.Mock(name="go_client"),
        }
        test_case.client_runners = runners

        barrier = threading.Barrier(3, timeout=5)

        def _fake_start(server_target, *, client_runner=None, **kwargs):
            del server_target, kwargs
            barrier.wait()
            if client_runner is runners["java"]:
                raise RuntimeError("java pod failed to start")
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
                "go": clients_by_runner[runners["go"]],
            },
        )
        self.assertEqual(len(test_case._multi_client_results["java"]["errors"]), 1)
        self.assertEqual(len(test_case._multi_client_results["cpp"]["errors"]), 0)
        self.assertEqual(len(test_case._multi_client_results["go"]["errors"]), 0)

    def test_for_each_client_isolates_steps_and_writes_per_lang_xml(self):
        class _DummyCase(RegularXdsKubernetesTestCase):
            @classmethod
            def setUpClass(cls):
                pass

            def setUp(self):
                pass

            def tearDown(self):
                pass

            def test_multi(self):
                pass

        case = _DummyCase("test_multi")
        case.multi_client_mode = True
        case.client_images = {
            "cpp": "img/cpp:master",
            "java": "img/java:master",
            "go": "img/go:master",
        }
        case._multi_client_start_monotonic = time.monotonic()
        case._multi_client_results = {
            "cpp": {"steps": [], "errors": []},
            "java": {"steps": [], "errors": []},
            "go": {"steps": [], "errors": []},
        }

        cpp_client = mock.Mock(name="cpp_client")
        java_client = mock.Mock(name="java_client")
        go_client = mock.Mock(name="go_client")
        clients = {"cpp": cpp_client, "java": java_client, "go": go_client}

        step2_visited = []
        lock = threading.Lock()

        def _step1(client):
            if client is java_client:
                raise AssertionError("java failed step1")

        def _step2(client):
            with lock:
                step2_visited.append(client)

        case.forEachClient(clients, "step1", _step1)
        case.forEachClient(clients, "step2", _step2)

        # Healthy clients still ran step2; failed java was skipped on step2.
        self.assertCountEqual(step2_visited, [cpp_client, go_client])

        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch(
                "framework.helpers.logs.log_get_root_dir",
                return_value=pathlib.Path(tmpdir),
            ):
                written = case._write_multi_client_sponge_reports()
            self.assertCountEqual(written.keys(), ["cpp", "java", "go"])

            cpp_root = ET.parse(written["cpp"]).getroot()
            self.assertEqual(cpp_root.attrib["failures"], "0")
            self.assertIsNone(cpp_root.find(".//failure"))

            go_root = ET.parse(written["go"]).getroot()
            self.assertEqual(go_root.attrib["failures"], "0")
            self.assertIsNone(go_root.find(".//failure"))

            java_root = ET.parse(written["java"]).getroot()
            self.assertEqual(java_root.attrib["failures"], "1")
            failure_el = java_root.find(".//failure")
            self.assertIsNotNone(failure_el)
            self.assertIn("step1: AssertionError: java failed step1", failure_el.attrib["message"])

            java_log = (pathlib.Path(tmpdir) / "java" / "sponge_log.log").read_text(
                encoding="utf-8"
            )
            self.assertIn("Result: FAILED", java_log)
            self.assertIn("java failed step1", java_log)

    def test_pre_client_failure_marks_languages_skipped_not_passed(self):
        class _DummyCase(RegularXdsKubernetesTestCase):
            @classmethod
            def setUpClass(cls):
                pass

            def setUp(self):
                pass

            def tearDown(self):
                pass

            def test_multi(self):
                pass

        case = _DummyCase("test_multi")
        case.multi_client_mode = True
        case.client_images = {"cpp": "img/cpp:master", "go": "img/go:master"}
        case._multi_client_start_monotonic = time.monotonic()
        case._multi_client_results = {
            "cpp": {"steps": [], "errors": []},
            "go": {"steps": [], "errors": []},
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            written = case._write_multi_client_sponge_reports(
                output_root=pathlib.Path(tmpdir)
            )
            for lang in ("cpp", "go"):
                root = ET.parse(written[lang]).getroot()
                self.assertEqual(root.attrib["skipped"], "1")
                self.assertEqual(root.attrib["failures"], "0")
                self.assertIsNotNone(root.find(".//skipped"))
                log_text = (
                    pathlib.Path(tmpdir) / lang / "sponge_log.log"
                ).read_text(encoding="utf-8")
                self.assertIn("Result: SKIPPED", log_text)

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

    def test_cleanup_skips_td_and_server_for_keep_and_reuse(self):
        for strategy in ("keep", "reuse"):
            with self.subTest(strategy=strategy):
                test_case = mock.create_autospec(
                    IsolatedXdsKubernetesTestCase, instance=True
                )
                test_case.server_strategy = strategy
                test_case.resource_suffix = "static-1"
                test_case.server_xds_port = 18080
                test_case.force_cleanup = True
                test_case.td = mock.Mock()
                test_case.server_runner = mock.Mock()
                cpp_runner = mock.Mock(name="cpp_runner")
                test_case.client_runners = {"cpp": cpp_runner}

                IsolatedXdsKubernetesTestCase.cleanup(test_case)

                cpp_runner.cleanup.assert_called_once_with(
                    force=True, force_namespace=True
                )
                test_case.td.cleanup.assert_not_called()
                test_case.server_runner.cleanup.assert_not_called()

    def test_start_test_servers_attaches_existing_in_reuse_mode(self):
        test_case = mock.create_autospec(
            RegularXdsKubernetesTestCase, instance=True
        )
        test_case.server_strategy = "reuse"
        test_case.server_port = 8080
        test_case.server_maintenance_port = 8080
        test_case.server_xds_host = "psm-grpc-server"
        test_case.server_xds_port = 18080
        test_case.server_xds_authority = ""
        mock_server = mock.Mock()
        test_case.server_runner = mock.Mock()
        test_case.server_runner.attach_existing.return_value = [mock_server]

        servers = RegularXdsKubernetesTestCase.startTestServers(
            test_case, replica_count=2
        )

        self.assertEqual(servers, [mock_server])
        test_case.server_runner.attach_existing.assert_called_once_with(
            replica_count=2, test_port=8080, maintenance_port=8080
        )
        test_case.server_runner.run.assert_not_called()
        mock_server.set_xds_address.assert_called_once_with(
            "psm-grpc-server", 18080, ""
        )

    def test_security_class_reuse_patches_backend_and_cleans_only_policies(self):
        test_case = mock.create_autospec(
            SecurityXdsKubernetesTestCase, instance=True
        )
        test_case.reuse_class_td_and_server = True
        test_case.force_cleanup = True
        test_case.td = mock.Mock()
        test_case.client_runner = mock.Mock()
        test_case._class_test_server = mock.Mock(name="class_server")
        test_case.subTest.return_value.__enter__ = mock.Mock(return_value=None)
        test_case.subTest.return_value.__exit__ = mock.Mock(return_value=False)

        sec_settings = {"clientTlsPolicy": "projects/p/clientTlsPolicies/c"}
        server = SecurityXdsKubernetesTestCase.setupSecurityBackendAndServer(
            test_case, sec_settings
        )
        self.assertIs(server, test_case._class_test_server)
        test_case.td.backend_service_patch_security_settings.assert_called_once_with(
            sec_settings
        )
        test_case.td.create_backend_service.assert_not_called()

        SecurityXdsKubernetesTestCase._cleanup_method_security_resources(
            test_case
        )
        test_case.client_runner.cleanup.assert_called_once_with(
            force=True, force_namespace=True
        )
        test_case.td.cleanup_security_policies.assert_called_once_with(
            force=True
        )
        test_case.td.cleanup.assert_not_called()


if __name__ == "__main__":
    absltest.main()
