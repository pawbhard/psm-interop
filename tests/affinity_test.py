# Copyright 2021 gRPC authors.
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
import logging
import time
from typing import List

from absl import flags
from absl.testing import absltest
from typing_extensions import override

from framework import xds_k8s_flags
from framework import xds_k8s_testcase
from framework.helpers import skips
from framework.rpc import grpc_channelz
from framework.rpc import grpc_testing
from framework.test_app.runners.k8s import k8s_xds_client_runner

logger = logging.getLogger(__name__)
flags.adopt_module_key_flags(xds_k8s_testcase)

# Type aliases
_XdsTestServer = xds_k8s_testcase.XdsTestServer
_XdsTestClient = xds_k8s_testcase.XdsTestClient
_ChannelzChannelState = grpc_channelz.ChannelState
KubernetesClientRunner = k8s_xds_client_runner.KubernetesClientRunner
_Lang = skips.Lang

# Testing consts
_TEST_AFFINITY_METADATA_KEY = "xds_md"
_TD_PROPAGATE_CHECK_INTERVAL_SEC = 10
_TD_PROPAGATE_TIMEOUT = 600
_REPLICA_COUNT = 3
_RPC_COUNT = 100


class AffinityTest(xds_k8s_testcase.RegularXdsKubernetesTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Force the python client to use the reference server image (Java)
        # because the python server doesn't yet support set_not_serving RPC.
        # TODO(https://github.com/grpc/grpc/issues/30635): Remove when resolved.
        if cls.lang_spec.client_lang == _Lang.PYTHON:
            cls.server_image = xds_k8s_flags.SERVER_IMAGE_CANONICAL.value

    @staticmethod
    def is_supported(config: skips.TestConfig) -> bool:
        if config.client_lang in _Lang.CPP | _Lang.JAVA:
            return config.version_gte("v1.40.x")
        elif config.client_lang == _Lang.GO:
            return config.version_gte("v1.41.x")
        elif config.client_lang == _Lang.NODE:
            return config.version_gte("v1.10.x")
        return True

    @override
    def initKubernetesClientRunner(self, **kwargs) -> KubernetesClientRunner:
        kwargs.setdefault("reuse_namespace", True)
        return super().initKubernetesClientRunner(**kwargs)

    def test_affinity(self) -> None:  # pylint: disable=too-many-statements
        with self.subTest("00_create_health_check"):
            self.td.create_health_check()

        with self.subTest("01_create_backend_services"):
            self.td.create_backend_service(
                affinity_header=_TEST_AFFINITY_METADATA_KEY
            )

        with self.subTest("02_create_url_map"):
            self.td.create_url_map(self.server_xds_host, self.server_xds_port)

        with self.subTest("03_create_target_proxy"):
            self.td.create_target_proxy()

        with self.subTest("04_create_forwarding_rule"):
            self.td.create_forwarding_rule(self.server_xds_port)

        test_servers: List[_XdsTestServer]
        with self.subTest("05_start_test_servers"):
            test_servers = self.startTestServers(replica_count=_REPLICA_COUNT)

        with self.subTest("06_add_server_backends_to_backend_services"):
            self.setupServerBackends()

        with self.subTest("06a_wait_for_endpoints_propagation"):
            # Start a temporary client to verify all endpoints are reported by TD.
            # This is to address flakiness where the main client starts with
            # a partial list of endpoints.
            temp_client = self.startTestClient(test_servers[0])
            self.assertHealthyEndpointsCount(temp_client, _REPLICA_COUNT)
            self.client_runner.cleanup(force_namespace=False)

        test_clients: dict[str, _XdsTestClient]
        with self.subTest("07_start_test_client"):
            test_clients = self.startTestClients(
                test_servers[0],
                rpc="EmptyCall",
                metadata="EmptyCall:%s:123" % _TEST_AFFINITY_METADATA_KEY,
            )

        def _validate_affinity_csds(client: _XdsTestClient) -> None:
            # Validate the number of received endpoints and affinity configs.
            parsed = client.csds.fetch_client_status_parsed(
                log_level=logging.INFO
            )
            self.assertIsNotNone(parsed)
            logging.info("Client received CSDS response: %s", parsed)
            self.assertHealthyEndpointsCount(client, _REPLICA_COUNT)
            self.assertEqual(
                parsed.rds["virtualHosts"][0]["routes"][0]["route"][
                    "hashPolicy"
                ][0]["header"]["headerName"],
                _TEST_AFFINITY_METADATA_KEY,
            )
            self.assertEqual(parsed.cds[0]["lbPolicy"], "RING_HASH")

        self.forEachClient(
            test_clients,
            "07a_validate_affinity_csds",
            _validate_affinity_csds,
        )

        self.forEachClient(
            test_clients,
            "08_test_client_xds_config_exists",
            self.assertXdsConfigExists,
        )

        self.forEachClient(
            test_clients,
            "09_test_server_received_rpcs_from_test_client",
            self.assertSuccessfulRpcs,
        )

        first_backend_by_client: dict[int, str] = {}

        def _check_first_100_affinity_rpcs(client: _XdsTestClient) -> None:
            rpc_stats = self.getClientRpcStats(client, _RPC_COUNT)
            rpc_distribution = grpc_testing.RpcDistributionStats.from_message(
                rpc_stats
            )
            self.assertEqual(1, rpc_distribution.num_peers)

            # Check subchannel states. One should be READY.
            ready_channels = client.find_subchannels_with_state(
                _ChannelzChannelState.READY
            )
            self.assertLen(
                ready_channels,
                1,
                msg=(
                    "(AffinityTest) The client expected to have one READY"
                    " subchannel to one of the test servers. Found"
                    f" {len(ready_channels)} instead."
                ),
            )
            first_backend_by_client[id(client)] = list(
                rpc_distribution.raw["rpcsByPeer"].keys()
            )[0]

        self.forEachClient(
            test_clients,
            "10_first_100_affinity_rpcs_pick_same_backend",
            _check_first_100_affinity_rpcs,
        )

        turned_down_backends = set(first_backend_by_client.values())
        with self.subTest("11_turn_down_server_in_use"):
            for server in test_servers:
                if server.hostname in turned_down_backends:
                    server.set_not_serving()

        expected_healthy_after_turndown = _REPLICA_COUNT - len(
            turned_down_backends
        )

        def _wait_for_unhealthy(client: _XdsTestClient) -> None:
            deadline = time.time() + _TD_PROPAGATE_TIMEOUT
            parsed = None
            try:
                while time.time() < deadline:
                    parsed = client.csds.fetch_client_status_parsed(
                        log_level=logging.INFO
                    )
                    self.assertIsNotNone(parsed)
                    if len(parsed.endpoints) == expected_healthy_after_turndown:
                        break
                    logging.info(
                        (
                            "CSDS got unexpected endpoints, will retry after %d"
                            " seconds"
                        ),
                        _TD_PROPAGATE_CHECK_INTERVAL_SEC,
                    )
                    time.sleep(_TD_PROPAGATE_CHECK_INTERVAL_SEC)
                else:
                    self.fail(
                        "unhealthy status did not propagate after 600 seconds"
                    )
            finally:
                logging.info("Client received CSDS response: %s", parsed)

        self.forEachClient(
            test_clients,
            "12_wait_for_unhealth_status_propagation",
            _wait_for_unhealthy,
        )

        def _check_next_100_affinity_rpcs(client: _XdsTestClient) -> None:
            rpc_stats = self.getClientRpcStats(client, _RPC_COUNT)
            rpc_distribution = grpc_testing.RpcDistributionStats.from_message(
                rpc_stats
            )
            self.assertEqual(1, rpc_distribution.num_peers)
            new_backend_inuse = list(rpc_distribution.raw["rpcsByPeer"].keys())[
                0
            ]
            self.assertNotEqual(
                new_backend_inuse, first_backend_by_client[id(client)]
            )

        self.forEachClient(
            test_clients,
            "13_next_100_affinity_rpcs_pick_different_backend",
            _check_next_100_affinity_rpcs,
        )


if __name__ == "__main__":
    absltest.main(failfast=True)
