"""The subscription record: what its manifest declares and how a charge's
version is chosen. Not run: testing is off."""

from datetime import UTC, datetime
from types import SimpleNamespace

from dotmac_subscriptions.charges import _in_force
from dotmac_subscriptions.manifest import CHARGE_SOURCE, module
from dotmac_subscriptions.statuses import causes_of, held_causes


def _version(starts: int, ends: int | None) -> SimpleNamespace:
    return SimpleNamespace(
        starts_at=datetime(2026, starts, 1, tzinfo=UTC),
        ends_at=None if ends is None else datetime(2026, ends, 1, tzinfo=UTC),
    )


def test_the_version_in_force_is_not_the_planned_one() -> None:
    current, planned = _version(1, 6), _version(6, None)
    assert _in_force([current, planned], datetime(2026, 3, 1, tzinfo=UTC)) is current
    assert _in_force([current, planned], datetime(2026, 7, 1, tzinfo=UTC)) is planned
    assert _in_force([planned], datetime(2026, 3, 1, tzinfo=UTC)) is None


def test_causes_are_held_as_one_field() -> None:
    assert held_causes(causes_of("staff holiday")) == "holiday staff"
    assert held_causes(frozenset()) is None


def test_the_manifest_declares_the_run_and_its_source() -> None:
    jobs = {job.code: job.permissions for job in module.jobs}
    assert jobs == {
        "movements": (),
        "credit_unused_days": ("billing.invoice.credit",),
        "settle_upgrades": (
            "billing.invoice.issue",
            "billing.payment.spread",
            "billing.funding.hold",
            "billing.funding.use",
            "billing.funding.release",
            "billing.tax.record",
        ),
        "planned_steps": (
            "subscriptions.subscription.cancel",
            "subscriptions.subscription.suspend",
        ),
        "end_pauses": ("subscriptions.subscription.activate",),
        "expire_subscriptions": ("subscriptions.subscription.cancel",),
        "charge_run": (
            "subscriptions.subscription.activate",
            "subscriptions.subscription.cancel",
            "billing.invoice.credit",
            "billing.invoice.issue",
            "billing.payment.spread",
            "billing.funding.hold",
            "billing.funding.use",
            "billing.funding.release",
            "billing.tax.record",
        ),
    }
    assert [c.entry for c in module.contributions] == [CHARGE_SOURCE]
    assert module.tenant_dependencies == ("money_flows", "billing")
    assert module.dependencies == ("customers", "durable_timers")
    assert "customer_catalog.v1" not in module.requires
    assert "customer_catalog.v1" in module.tenant_requires
    assert not any(name.endswith(".take_over") for name in module.commands)
