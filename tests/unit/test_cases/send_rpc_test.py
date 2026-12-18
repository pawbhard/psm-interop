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
"""Unit tests for synchronous per-RPC SendRpc client helpers."""

import datetime
from unittest import mock

from absl.testing import absltest
import grpc

from framework.rpc import grpc_testing
from framework.test_app import client_app
from protos.grpc.testing import messages_pb2


class _FakeRpcError(grpc.RpcError):
    def __init__(self, code: grpc.StatusCode):
        super().__init__()
        self._code = code

    def code(self) -> grpc.StatusCode:
        return self._code


class SendRpcTest(absltest.TestCase):

    def _make_client(self) -> client_app.XdsTestClient:
        return client_app.XdsTestClient(
            ip="127.0.0.1",
            rpc_port=8081,
            server_target="xds:///test:8080",
            hostname="test-client-0",
        )

    def test_send_rpc_builds_request_and_deadline(self):
        cfg_client = grpc_testing.XdsUpdateClientConfigureServiceClient(
            channel=mock.MagicMock(), log_target="test:8081"
        )
        expected = messages_pb2.SendRpcResponse(
            status_code=grpc.StatusCode.OK.value[0],
            peer="backend-1",
            server_id="go_server",
            latency_ms=12,
        )
        with mock.patch.object(
            cfg_client, "call_unary_with_deadline", return_value=expected
        ) as call_mock:
            resp = cfg_client.send_rpc(
                rpc_type=grpc_testing.RPC_TYPE_UNARY_CALL,
                request_metadata=(("test", "host-wildcard"),),
                timeout_ms=3500,
                request_payload_size=16,
                response_payload_size=64,
                response_metadata_keys=("hostname", "x-custom"),
                channel_index=1,
            )

        self.assertEqual(resp, expected)
        call_mock.assert_called_once()
        kwargs = call_mock.call_args.kwargs
        self.assertEqual(kwargs["rpc"], "SendRpc")
        # ceil(3500ms) = 4s + 10s buffer = 14s
        self.assertEqual(kwargs["deadline_sec"], 14)
        req = kwargs["req"]
        self.assertEqual(
            req.rpc_type, messages_pb2.ClientConfigureRequest.UNARY_CALL
        )
        self.assertEqual(req.timeout_ms, 3500)
        self.assertEqual(req.request_payload_size, 16)
        self.assertEqual(req.response_payload_size, 64)
        self.assertEqual(req.channel_index, 1)
        self.assertEqual(len(req.request_metadata), 1)
        self.assertEqual(req.request_metadata[0].key, "test")
        self.assertEqual(req.request_metadata[0].value, "host-wildcard")
        self.assertEqual(
            list(req.response_metadata_keys), ["hostname", "x-custom"]
        )

    def test_warmup_send_rpc_retries_transient_first_rpc_failures(self):
        client = self._make_client()
        responses = [
            messages_pb2.SendRpcResponse(
                status_code=grpc.StatusCode.UNAVAILABLE.value[0],
                status_message="connecting",
            ),
            messages_pb2.SendRpcResponse(
                status_code=grpc.StatusCode.DEADLINE_EXCEEDED.value[0],
                status_message="xds warming up",
            ),
            messages_pb2.SendRpcResponse(
                status_code=grpc.StatusCode.OK.value[0],
                peer="backend-1",
            ),
        ]
        with mock.patch.object(
            client, "send_rpc", side_effect=responses
        ) as send_mock:
            resp = client.warmup_send_rpc(
                wait_interval=datetime.timedelta(milliseconds=1),
                timeout=datetime.timedelta(seconds=5),
            )

        self.assertEqual(resp.status_code, grpc.StatusCode.OK.value[0])
        self.assertEqual(resp.peer, "backend-1")
        self.assertEqual(send_mock.call_count, 3)

    def test_supports_send_rpc_true_and_cached(self):
        client = self._make_client()
        with mock.patch.object(
            client,
            "send_rpc",
            return_value=messages_pb2.SendRpcResponse(status_code=0),
        ) as send_mock:
            self.assertTrue(client.supports_send_rpc())
            self.assertTrue(client.supports_send_rpc())
        self.assertEqual(send_mock.call_count, 1)

    def test_supports_send_rpc_false_on_unimplemented(self):
        client = self._make_client()
        with mock.patch.object(
            client,
            "send_rpc",
            side_effect=_FakeRpcError(grpc.StatusCode.UNIMPLEMENTED),
        ) as send_mock:
            self.assertFalse(client.supports_send_rpc())
            self.assertFalse(client.supports_send_rpc())
        self.assertEqual(send_mock.call_count, 1)


if __name__ == "__main__":
    absltest.main()
