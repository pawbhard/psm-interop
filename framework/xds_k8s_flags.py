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
from collections.abc import Sequence
from typing import Optional

from absl import flags

# GCP
KUBE_CONTEXT = flags.DEFINE_string(
    "kube_context", default=None, help="Kubectl context to use"
)
SECONDARY_KUBE_CONTEXT = flags.DEFINE_string(
    "secondary_kube_context",
    default=None,
    help="Secondary kubectl context to use for cluster in another region",
)
GCP_SERVICE_ACCOUNT = flags.DEFINE_string(
    "gcp_service_account",
    default=None,
    help="GCP Service account for GKE workloads to impersonate",
)
TD_BOOTSTRAP_IMAGE = flags.DEFINE_string(
    "td_bootstrap_image",
    default=None,
    help="Traffic Director gRPC Bootstrap Docker image",
)

# Test app
SERVER_IMAGE = flags.DEFINE_string(
    "server_image", default=None, help="Server Docker image name"
)
SERVER_IMAGE_CANONICAL = flags.DEFINE_string(
    "server_image_canonical",
    default=None,
    help=(
        "The canonical implementation of the xDS test server.\n"
        "Can be used in tests where language-specific xDS test server"
        "does not exist, or missing a feature required for the test."
    ),
)
CSM_SERVER_IMAGE_CANONICAL = flags.DEFINE_string(
    "csm_server_image_canonical",
    default=None,
    help=(
        "The canonical implementation of the CSM xDS test server.\n"
        "Can be used in tests where language-specific xDS test server"
        "does not exist, or missing a feature required for the test."
    ),
)
CLIENT_IMAGE = flags.DEFINE_string(
    "client_image", default=None, help="Client Docker image name"
)
CLIENT_IMAGES = flags.DEFINE_list(
    "client_images",
    default=[],
    help=(
        "Optional comma-separated list of lang=image pairs for multi-client"
        " fan-out against a single test server (e.g."
        " cpp=us-docker.pkg.dev/.../cpp-client:master,java=...). When set,"
        " takes precedence over --client_image in multi-client tests."
    ),
)
SERVER_STRATEGY = flags.DEFINE_enum(
    "server_strategy",
    default="create",
    enum_values=["create", "keep", "reuse"],
    help=(
        "Lifecycle strategy for TD and test server resources: "
        "'create' (default: create and tear down per test), "
        "'keep' (create and keep warm after test; requires --resource_suffix "
        "and non-zero --server_xds_port), or "
        "'reuse' (attach to existing warm TD and server without creating or "
        "deleting them; requires --resource_suffix and non-zero "
        "--server_xds_port)."
    ),
)
DEBUG_USE_PORT_FORWARDING = flags.DEFINE_bool(
    "debug_use_port_forwarding",
    default=False,
    help="Development only: use kubectl port-forward to connect to test app",
)
ENABLE_WORKLOAD_IDENTITY = flags.DEFINE_bool(
    "enable_workload_identity",
    default=True,
    help="Enable the WorkloadIdentity feature",
)
WORKLOAD_IDENTITY_IAM_POLICY_BINDING = flags.DEFINE_bool(
    "workload_identity_iam_policy_binding",
    default=True,
    help="Create I Am policy binding for workload identity role on the"
    "k8s service account to impersonate GCP service account",
)
flags.mark_flags_as_required(
    [
        "kube_context",
        "td_bootstrap_image",
        "server_image",
    ]
)
flags.register_multi_flags_validator(
    ["client_image", "client_images"],
    lambda values: bool(values["client_image"] or values["client_images"]),
    message="Either --client_image or --client_images must be set.",
)


def parse_client_images(
    raw_entries: Sequence[str],
    fallback_client_image: Optional[str] = None,
) -> dict[str, str]:
    """Parses --client_images entries (lang=image) into an ordered mapping."""
    if not raw_entries:
        if fallback_client_image:
            return {"default": fallback_client_image}
        return {}

    parsed: dict[str, str] = {}
    for entry in raw_entries:
        if "=" not in entry:
            raise ValueError(
                f"Invalid --client_images entry {entry!r}; expected lang=image."
            )
        lang, image = entry.split("=", 1)
        lang = lang.strip().lower()
        image = image.strip()
        if not lang or not image:
            raise ValueError(
                f"Invalid --client_images entry {entry!r}; both lang and image"
                " must be non-empty."
            )
        if lang in parsed:
            raise ValueError(
                f"Duplicate language {lang!r} in --client_images."
            )
        parsed[lang] = image
    return parsed


def require_secondary_context(filename: str):
    """
    Makes secondary_kube_context flag required and adds the non-empty validator.

    Typical usage example:

      xds_k8s_flags.require_secondary_context(__file__)
    """
    flags.mark_flag_as_required("secondary_kube_context")

    def _val_not_empty(val: str) -> bool:
        # Do not allow whitespace-only values to produce a better error.
        return bool(val.strip())

    flags.register_validator(
        "secondary_kube_context",
        _val_not_empty,
        message=(
            f"{filename} requires non-empty secondary_kube_context to access"
            " the secondary k8s cluster"
        ),
    )
