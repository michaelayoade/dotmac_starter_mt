"""A hold billing releases by itself: the charge waits for money again.

The held state is made as money flows makes it (a hold of the charge's money,
its day and hold on the row); the release is billing's command. Not written
here: use after the invoice, and two holds with one still covered. Not run.
"""

from __future__ import annotations

from datetime import timedelta

from dotmac_billing import HELD_FOR_CHARGE
from dotmac_billing.holds import HoldMoney, ReleaseHeldMoney
from dotmac_billing.manifest import module as billing_module
from dotmac_billing.money_commands import BillingPorts
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.money import Money, currency
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    active_permissions,
    install_permissions,
)
from dotmac_kernel.planes import ModulePlane
from dotmac_money_flows import FundedChargeState
from dotmac_money_flows._billing_road import run_billing
from dotmac_money_flows.funded_charge import charge_ref_for
from dotmac_money_flows.models import FundedChargeInstance
from sqlalchemy import select

from tests import test_billing_isolation as b
from tests.money_flows_fixtures import (
    BASE,
    FakeChargeSource,
    assembly_start,
    deposit,
    make_funded_ports,
    session,
    unrestricted,
)
from tests.test_money_flows_funded_charge_pg import _access, _world, scratch

__all__ = ["scratch"]

_JOBS = ModuleManifest(
    code="letgo",
    version="0.1.0",
    jobs=(
        JobSpec(
            code="all",
            handler="tests.money_flows_fixtures:session",
            plane=ModulePlane.TENANT,
            interval_seconds=60,
            permissions=("billing.funding.hold", "billing.funding.release"),
            description="Tests.",
        ),
    ),
)


def test_a_released_hold_puts_the_charge_back_to_waiting(scratch) -> None:
    scope, (account,) = _world(scratch)
    source = FakeChargeSource()
    ports = make_funded_ports(source)
    key = source.add(scope, account, "renewal", service_ref="service:one")
    assert assembly_start(scratch, scope, key, ports).state is FundedChargeState.PENDING
    deposit(scratch, scope, account, "200.00")
    billing = BillingPorts(numbering=ports.numbering)

    with session(scratch, scope):
        before = active_permissions()
        install_permissions(PermissionCatalogue.from_manifests([billing_module, _JOBS]))
        try:
            with job_run("letgo.all"), b._session(scratch[1], scope) as db:
                row = db.scalars(select(FundedChargeInstance)).one()
                hold_id = run_billing(
                    db,
                    scope,
                    "billing.funding.hold",
                    HoldMoney(
                        billing_account_id=account,
                        amount=Money.of("107.50", currency("NGN")),
                        why=HELD_FOR_CHARGE,
                        source_system=key.source_system,
                        source_kind=key.source_kind,
                        source_fact_id=key.source_fact_id,
                        source_fact_version=key.source_fact_version,
                        held_from=BASE,
                    ),
                    key="letgo:hold",
                    at=BASE,
                    ports=billing,
                )
                row.paid_from, row.hold_id = BASE, hold_id
                row.version += 1
                db.flush()
                version = row.version
                assert row.charge_ref == charge_ref_for(key)
                run_billing(
                    db,
                    scope,
                    "billing.funding.release",
                    ReleaseHeldMoney(billing_account_id=account, hold_id=hold_id),
                    key="letgo:release",
                    at=BASE + timedelta(hours=1),
                    ports=billing,
                )
                db.refresh(row)
                assert (row.paid_from, row.hold_id) == (None, None)
                assert row.version == version + 1
                db.commit()
        finally:
            install_permissions(before)
    assert unrestricted(scratch, scope, account) == b._money("200.00").amount
    assert _access(scratch, scope)[-1]["active"] is False
