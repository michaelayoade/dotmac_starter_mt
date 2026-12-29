"""A charge that says it is exempt is not one that names no tax rate."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_billing import BillingRuleViolation, service
from dotmac_kernel.cache import TenantScope


def _command(*, exempt: bool, tax: int) -> SimpleNamespace:
    return SimpleNamespace(
        tax_snapshots=(),
        tax_evidence=(),
        exempt=exempt,
        tax_amount=SimpleNamespace(amount=tax),
    )


@pytest.mark.parametrize(
    "exempt, tax, passes",
    [(True, 0, True), (False, 0, False), (True, 5, False)],
)
def test_only_an_exempt_charge_without_tax_passes(
    monkeypatch, exempt: bool, tax: int, passes: bool
) -> None:
    monkeypatch.setattr(service, "resolve", lambda *a, **k: True)  # the check on
    scope = TenantScope("00000000-0000-0000-0000-000000000001")
    command = _command(exempt=exempt, tax=tax)
    if passes:
        service._require_tax_rate(None, command, scope=scope)
        return
    with pytest.raises(BillingRuleViolation) as refused:
        service._require_tax_rate(None, command, scope=scope)
    assert refused.value.code.endswith("tax_rate_missing")
