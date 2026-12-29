"""Per-service desired access policy."""

from dotmac_service_access_policy.contracts import (
    AccessDecision,
    AccessInputDecision,
    AccessSignal,
    DesiredAccess,
    OpenCause,
    RecordAccessInputV2,
    ResolveDesiredAccess,
)
from dotmac_service_access_policy.manifest import module
from dotmac_service_access_policy.migrations import versions_dir
from dotmac_service_access_policy.models import PlanPolicyLink
from dotmac_service_access_policy.service import (
    AccessCauses,
    bind_causes,
    decide,
    resolve_desired_access,
    signal_of,
)
from dotmac_service_access_policy.versioning import (
    StoredAccessStamp,
    decide_access_input,
    decide_unversioned_write,
)

__version__ = "0.1.0a4"
__all__ = [
    "AccessCauses",
    "AccessDecision",
    "AccessInputDecision",
    "AccessSignal",
    "DesiredAccess",
    "OpenCause",
    "PlanPolicyLink",
    "RecordAccessInputV2",
    "ResolveDesiredAccess",
    "StoredAccessStamp",
    "__version__",
    "bind_causes",
    "decide",
    "decide_access_input",
    "decide_unversioned_write",
    "module",
    "resolve_desired_access",
    "signal_of",
    "versions_dir",
]
