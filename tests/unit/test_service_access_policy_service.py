"""Access is worked out from the causes a service holds, and stored nowhere."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_service_access_policy import (
    AccessSignal,
    DesiredAccess,
    OpenCause,
    ResolveDesiredAccess,
    bind_causes,
    decide,
    resolve_desired_access,
)

_SCOPE = TenantScope(uuid.uuid4())
_ASK = ResolveDesiredAccess("service", datetime(2030, 1, 1, tzinfo=UTC))


class _Causes:
    def __init__(self, held: list[OpenCause] | None) -> None:
        self.held = held

    def open_causes(self, db, tenant_id, service_reference):
        return self.held


def test_deny_comes_before_restrict_and_has_a_fixed_order() -> None:
    assert decide([AccessSignal.FUP_EXHAUSTED]) == (
        DesiredAccess.RESTRICT,
        "FUP_EXHAUSTED",
    )
    assert decide([AccessSignal.PREPAID_DEPLETED, AccessSignal.ADMIN_HOLD]) == (
        DesiredAccess.DENY,
        "ADMIN_HOLD",
    )
    assert decide([]) == (DesiredAccess.ALLOW, "POLICY_CLEAR")


def test_the_answer_follows_the_open_causes() -> None:
    bind_causes(_Causes([OpenCause("not_paid", "collections")]))
    try:
        said = resolve_desired_access(None, scope=_SCOPE, command=_ASK)
    finally:
        bind_causes(None)
    assert (said.desired_access, said.reason_code) == (
        DesiredAccess.DENY,
        "COLLECTIONS_HOLD",
    )


@pytest.mark.parametrize("port", [None, _Causes(None)])
def test_an_unknown_service_is_never_allowed(port) -> None:
    bind_causes(port)
    try:
        with pytest.raises(LookupError):
            resolve_desired_access(None, scope=_SCOPE, command=_ASK)
    finally:
        bind_causes(None)
