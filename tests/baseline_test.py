# Copyright 2020 gRPC authors.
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

from framework import xds_k8s_flags
from framework import xds_k8s_testcase

logger = logging.getLogger(__name__)
flags.adopt_module_key_flags(xds_k8s_testcase)

# Type aliases
_XdsTestServer = xds_k8s_testcase.XdsTestServer
_XdsTestClient = xds_k8s_testcase.XdsTestClient


class BaselineTest(xds_k8s_testcase.RegularXdsKubernetesTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if cls.multi_client_mode and xds_k8s_flags.SERVER_IMAGE_CANONICAL.value:
            cls.server_image = xds_k8s_flags.SERVER_IMAGE_CANONICAL.value

    def test_traffic_director_grpc_setup(self):
        test_server: _XdsTestServer = self.setupClassicTdAndServers()[0]

        with self.subTest("7_start_test_client"):
            test_clients: dict[str, _XdsTestClient] = self.startTestClients(
                test_server
            )

        self.forEachClient(
            test_clients,
            "8_test_client_xds_config_exists",
            self.assertXdsConfigExists,
        )

        self.forEachClient(
            test_clients,
            "9_test_server_received_rpcs_from_test_client",
            self.assertSuccessfulRpcs,
        )


if __name__ == "__main__":
    absltest.main(failfast=True)
