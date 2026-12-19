"""The ONE `dotmac_deployment_foundation.execution_bindings` entry point.

`bindings()` sets only `build_recovery_session`, plus the rehearsal admission
provider once one exists. It carries no deployment capability: no `build_effects`,
no verifier, no authority.

**The admission provider is NOT here yet.** Foundation refuses
`restore-rehearsal --execute` before its first effect unless a positive
`restore_rehearsal_admission_provider` is installed, and that provider is
security-critical (the design's S4: it reads a signed, short-lived host-admission
observation from a root-owned materials document and needs the Gate-0 issuer).
Until S4 lands, `None` is deliberate: the refusing provider stays selected and a
rehearsal through the installed CLI refuses with zero containers.

Install this distribution ONLY into a dedicated rehearsal environment; see
`environment.py`.
"""

from __future__ import annotations

from dotmac_deployment_foundation.execution_bindings import ExecutionBindings

from .session import build_recovery_session

__all__ = ["PROVIDER_NAME", "bindings"]

#: The entry point's name; Foundation checks it equals `ExecutionBindings.provider`.
PROVIDER_NAME = "recovery-rehearsal"


def bindings() -> ExecutionBindings:
    return ExecutionBindings(
        provider=PROVIDER_NAME,
        build_recovery_session=build_recovery_session,
        restore_rehearsal_admission_provider=None,
    )
