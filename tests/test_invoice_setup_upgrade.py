"""mf_0022 and ac_0031 on a database WITH rows: a filled earlier version keeps
its four rights (on a role, a machine key and a rule), its four settings and a
kept finding, each once; a way to pay recorded in the old table stops the step
before anything changes. Written, never run.
PostgreSQL only; skipped where no database is given.
"""

from __future__ import annotations

import json
import os
import uuid

import pytest
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from sqlalchemy import create_engine, text

from alembic import command
from alembic.config import Config
from tests import money_flows_fixtures as fixtures

#: The steps before the move, of each lineage.
BEFORE = ("mf_0021_asked_after_restore", "bi_0052_provider_returns")
_ACCOUNTING = (
    fixtures.ROOT
    / "packages/dotmac-accounting/src/dotmac_accounting/migrations/versions"
)
_WORKFLOW = (
    fixtures.ROOT / "packages/dotmac-workflow-runtime/src"
    "/dotmac_workflow_runtime/migrations/versions"
)
_MODULES = ("billing", "payments", "money_flows", "accounting", "workflow_runtime")
_WORDS = ("read", "change", "export", "import")
_SETTINGS = (
    ("company_charges_vat", "boolean", "false"),
    ("invoice_fact_kind", "string", "service"),
    ("invoice_series", "string", "made.up"),
    ("invoice_tax_basis", "string", "payment"),
)


@pytest.fixture
def scratch():
    with fixtures.scratch_database() as urls:
        yield urls


def _config() -> Config:
    config = Config(str(fixtures.ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(fixtures.ROOT / "alembic"))
    config.set_main_option(
        "version_locations",
        f"{fixtures.KERNEL} {fixtures.ASSEMBLY} {fixtures.BILLING} "
        f"{fixtures.PAYMENTS} {fixtures.FLOWS} {_ACCOUNTING} {_WORKFLOW}",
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


def _earlier(monkeypatch, admin_url: str) -> uuid.UUID:
    """The version before the move, with a company."""
    monkeypatch.setitem(os.environ, "MIGRATION_DATABASE_URL", admin_url)
    command.upgrade(_config(), "heads")
    command.downgrade(_config(), BEFORE[0])
    command.downgrade(_config(), BEFORE[1])
    command.downgrade(_config(), "ac_0030_totals_restore")
    return fixtures._tenant(admin_url)


def _a_right(admin_url: str, tenant: uuid.UUID, word: str = "change") -> None:
    role = uuid.uuid4()
    _rows(
        admin_url,
        tenant,
        "INSERT INTO public.roles (id, tenant_id, slug, name) "
        "VALUES (:id, :t, :n, :n)",
        id=role,
        n=f"finance-{word}",
    )
    _rows(
        admin_url,
        tenant,
        "INSERT INTO public.role_rights (id, tenant_id, role_id, code) "
        "VALUES (:id, :t, :r, :c)",
        id=uuid.uuid4(),
        r=role,
        c=f"money_flows.invoice_setup.{word}",
    )


def _held_rights(admin_url: str, tenant: uuid.UUID):
    return _rows(
        admin_url,
        tenant,
        "SELECT code FROM public.role_rights WHERE tenant_id = :t",
    )


def test_a_filled_earlier_version_keeps_each_once(scratch, monkeypatch) -> None:
    admin_url, _ = scratch
    tenant = _earlier(monkeypatch, admin_url)
    for word in _WORDS:
        _a_right(admin_url, tenant, word)
    every = json.dumps([f"money_flows.invoice_setup.{word}" for word in _WORDS])
    _rows(
        admin_url,
        tenant,
        "INSERT INTO public.machine_credentials "
        "(id, tenant_id, label, key_hash, scopes) VALUES (:id, :t, 'made up', "
        "'hmac-sha256:00', CAST(:s AS json))",
        id=uuid.uuid4(),
        s=every,
    )
    _rows(
        admin_url,
        tenant,
        "INSERT INTO mod_workflow.automation_rules (id, tenant_id, name, "
        "record_kind, event, event_value, offset_days, conditions, effect, "
        "effect_values, maker_id, position, stop_others, enabled, paused_reason, "
        "version, agreed_rights) VALUES (:id, :t, 'made up', 'invoice', 'made', "
        "'', 0, '[]', 'x', '{}', :id, 0, false, false, '', 1, CAST(:s AS json))",
        id=uuid.uuid4(),
        s=every,
    )
    for key, value_type, value in _SETTINGS:
        _rows(
            admin_url,
            tenant,
            "INSERT INTO public.domain_settings (id, tenant_id, scope_kind, domain, "
            "key, value_type, value_text, is_secret, is_active) VALUES (:id, :t, "
            "'tenant', 'money_flows', :k, :y, :v, false, true)",
            id=uuid.uuid4(),
            k=key,
            y=value_type,
            v=value,
        )
    _rows(
        admin_url,
        tenant,
        "INSERT INTO mod_accounting.money_exceptions (id, tenant_id, check_code, "
        "owner, record_kind, record_id, what, solve, solver_right, since) VALUES "
        "(:id, :t, 'money_flows.withholding_not_noted', 'money_flows', 'invoice', "
        "'one', 'withholding not noted', 'note it', 'billing.tax.record', "
        "'2026-12-01')",
        id=uuid.uuid4(),
    )

    command.upgrade(_config(), "heads")

    assert _rows(
        admin_url,
        tenant,
        "SELECT count(*) FROM mod_billing.invoice_payment_choices "
        "WHERE tenant_id = :t",
    ) == [(0,)]
    renamed = [f"billing.invoice_setup.{word}" for word in _WORDS]
    assert sorted(code for (code,) in _held_rights(admin_url, tenant)) == sorted(
        renamed
    )
    for sql in (
        "SELECT scopes FROM public.machine_credentials WHERE tenant_id = :t",
        "SELECT agreed_rights FROM mod_workflow.automation_rules "
        "WHERE tenant_id = :t",
    ):
        ((held,),) = _rows(admin_url, tenant, sql)
        assert sorted(held) == sorted(renamed)
    assert _rows(
        admin_url,
        tenant,
        "SELECT domain, key, value_text FROM public.domain_settings "
        "WHERE tenant_id = :t ORDER BY key",
    ) == [("billing", key, value) for key, _, value in _SETTINGS]
    assert _rows(
        admin_url,
        tenant,
        "SELECT check_code, owner, since::text FROM mod_accounting.money_exceptions "
        "WHERE tenant_id = :t",
    ) == [("billing.withholding_not_noted", "billing", "2026-12-01")]


def test_a_way_to_pay_in_the_old_table_stops_the_step(scratch, monkeypatch) -> None:
    admin_url, _ = scratch
    tenant = _earlier(monkeypatch, admin_url)
    _a_right(admin_url, tenant)
    _rows(
        admin_url,
        tenant,
        "INSERT INTO mod_mflows.invoice_payment_choices "
        "(id, tenant_id, currency_code, account_code) "
        "VALUES (:id, :t, 'NGN', 'main')",
        id=uuid.uuid4(),
    )
    with pytest.raises(RuntimeError, match="1 ways to pay"):
        command.upgrade(_config(), "heads")
    assert _rows(
        admin_url,
        tenant,
        "SELECT account_code FROM mod_mflows.invoice_payment_choices "
        "WHERE tenant_id = :t",
    ) == [("main",)]
    assert _held_rights(admin_url, tenant) == [("money_flows.invoice_setup.change",)]
