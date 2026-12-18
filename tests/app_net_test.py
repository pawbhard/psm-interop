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

from absl import flags
from absl.testing import absltest

from framework import xds_k8s_testcase

logger = logging.getLogger(__name__)
flags.adopt_module_key_flags(xds_k8s_testcase)

_XdsTestServer = xds_k8s_testcase.XdsTestServer
_XdsTestClient = xds_k8s_testcase.XdsTestClient


class AppNetTest(xds_k8s_testcase.AppNetXdsKubernetesTestCase):
    def test_ping_pong(self):
        test_server: _XdsTestServer = self.setupAppNetTdAndServers(
            replica_count=1
        )[0]

        test_clients: dict[str, _XdsTestClient]
        with self.subTest("6_start_test_client"):
            test_clients = self.startTestClients(
                test_server, config_mesh=self.td.mesh.name
            )

        self.forEachClient(
            test_clients,
            "7_assert_xds_config_exists",
            self.assertXdsConfigExists,
        )

        self.forEachClient(
            test_clients,
            "8_assert_successful_rpcs",
            self.assertSuccessfulRpcs,
        )


if __name__ == "__main__":
    absltest.main(failfast=True)
