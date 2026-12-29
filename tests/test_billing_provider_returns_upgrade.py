"""bi_0052 on a database WITH rows: the way up and the way down (job P). Written,
never run. PostgreSQL only; skipped where no database is given.
"""

from __future__ import annotations

import os
import uuid

import pytest
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from sqlalchemy import create_engine, text

from alembic import command
from alembic.config import Config
from tests import money_flows_fixtures as fixtures

BEFORE = "bi_0051_invoice_replaces"
AFTER = "bi_0052_provider_returns"
_MODULES = ("billing", "payments", "money_flows")


@pytest.fixture
def scratch():
    """A database for each case: what holds one's way down holds no other's."""
    with fixtures.scratch_database() as urls:
        yield urls


def _config() -> Config:
    config = Config(str(fixtures.ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(fixtures.ROOT / "alembic"))
    config.set_main_option(
        "version_locations",
        f"{fixtures.KERNEL} {fixtures.ASSEMBLY} {fixtures.BILLING} "
        f"{fixtures.PAYMENTS} {fixtures.FLOWS}",
    )
    config.attributes["module_plane_selections"] = tuple(
        ModulePlaneSelection(module=module, planes=(ModulePlane.TENANT,))
        for module in _MODULES
    )
    return config


def _rows(admin_url: str, tenant: uuid.UUID, sql: str, **values: object):
    engine = create_engine(admin_url)
    with engine.begin() as connection:
        connection.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(tenant)},
        )
        result = connection.execute(text(sql), {"t": tenant, **values})
        found = result.all() if result.returns_rows else []
    engine.dispose()
    return found


def test_rows_there_stay_as_they_were_and_the_way_down_refuses(
    scratch, monkeypatch
) -> None:
    admin_url, _ = scratch
    monkeypatch.setitem(os.environ, "MIGRATION_DATABASE_URL", admin_url)
    command.downgrade(_config(), BEFORE)
    tenant = fixtures._tenant(admin_url)
    _rows(
        admin_url,
        tenant,
        "INSERT INTO mod_billing.payout_bookings (id, tenant_id, payout_id, "
        "provider_type, reference, currency, paid_on, gross, net, fee, taken_off, "
        "lines, booked_by) VALUES (:id, :t, :id, 'paystack', 'PO-1', 'NGN', "
        "'2026-12-01', 100, 88.5, 1.5, 10, '[]', 'person')",
        id=uuid.uuid4(),
    )
    _rows(
        admin_url,
        tenant,
        "INSERT INTO mod_billing.bounced_money (id, tenant_id, "
        "billing_account_id, settlement_id, amount, currency, minor_units, "
        "recorded_at) VALUES (:id, :t, :id, :id, 10, 'NGN', 2, now())",
        id=uuid.uuid4(),
    )
    command.upgrade(_config(), AFTER)
    assert _rows(
        admin_url,
        tenant,
        "SELECT brought_back FROM mod_billing.payout_bookings WHERE tenant_id = :t",
    ) == [(0,)]
    assert _rows(
        admin_url,
        tenant,
        "SELECT posting_group_id FROM mod_billing.bounced_money WHERE tenant_id = :t",
    ) == [(None,)]
    assert (
        _rows(
            admin_url,
            tenant,
            "SELECT return_group_id FROM mod_billing.pay_back_postings "
            "WHERE tenant_id = :t",
        )
        == []
    )
    # nothing brought back, no loss: the way down passes, and up again
    command.downgrade(_config(), BEFORE)
    command.upgrade(_config(), AFTER)
    # a second company's row alone holds the way down: every company is asked
    other = fixtures._tenant(admin_url)
    _rows(
        admin_url,
        other,
        "INSERT INTO mod_billing.provider_losses (id, tenant_id, return_id, "
        "provider_type, reference, currency, day, amount, lines, booked_by) "
        "VALUES (:id, :t, :id, 'paystack', 'REF-1', 'NGN', '2026-12-28', 5, "
        "'[]', 'person')",
        id=uuid.uuid4(),
    )
    with pytest.raises(RuntimeError, match="the way down"):
        command.downgrade(_config(), BEFORE)


@pytest.mark.parametrize("what", ["owed", "loss"])
def test_a_step_of_money_taken_twice_holds_the_way_down(
    scratch, monkeypatch, what
) -> None:
    admin_url, _ = scratch
    monkeypatch.setitem(os.environ, "MIGRATION_DATABASE_URL", admin_url)
    command.upgrade(_config(), AFTER)
    tenant = fixtures._tenant(admin_url)
    # the step alone, without its account and entry: only the way down is asked
    engine = create_engine(admin_url)
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        connection.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(tenant)},
        )
        connection.execute(
            text(
                "INSERT INTO mod_billing.pay_back_postings (tenant_id, id, "
                "billing_account_id, posting_group_id, what, amount, request_ref, "
                "settlement_id, asked_group_id, return_group_id) VALUES (:t, :id, "
                ":id, :id, :what, 5, 'r', :id, :id, :id)"
            ),
            {"t": tenant, "id": uuid.uuid4(), "what": what},
        )
    engine.dispose()
    with pytest.raises(RuntimeError, match="the way down"):
        command.downgrade(_config(), BEFORE)
