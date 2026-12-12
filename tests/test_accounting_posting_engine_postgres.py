"""F12: the posting-intake ENGINE end to end on PostgreSQL, as a non-owner role.

Every engine call runs as ``app_user`` under FORCE ROW LEVEL SECURITY with the
tenant set per transaction, so the column-limited grants, the ac_0005 triggers
(including the posted-guard reversal arm), the savepoint isolation of a failing
row, and tenant isolation are proved on the real database, not on SQLite.

Hosted CI only (needs the migrated PostgreSQL fixtures).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from dotmac_accounting.contracts import (
    AccountClass,
    AccountKind,
    CreateAccount,
    CreateAccountCategory,
    CreateFiscalPeriod,
    CreateFiscalYear,
    IntakeNotEnabled,
    JournalStatus,
    NormalBalance,
    SavePostingRules,
    SetFrozenPostingSetting,
    SetPostingEnabled,
)
from dotmac_accounting.models import (
    JournalEntry,
    PostingIntakeConflict,
    PostingIntakeRow,
    PostingOpeningSeal,
)
from dotmac_accounting.posting_catalogue import RoleCatalogue, RoleCatalogueRegistry
from dotmac_accounting.posting_config import save_posting_rules
from dotmac_accounting.posting_contract import (
    IntakeState,
    OpeningSealSummary,
    RefusalReason,
    WaitingReason,
    WindowState,
)
from dotmac_accounting.posting_enable import (
    set_frozen_posting_setting,
    set_posting_enabled,
)
from dotmac_accounting.posting_engine import (
    receive,
    record_opening_seal,
    retry_due,
)
from dotmac_accounting.posting_health import ObservationCode, RecordingHealthSink
from dotmac_accounting.posting_runtime import PostingRuntime
from dotmac_accounting.posting_settings import DOMAIN, posting_setting_specs
from dotmac_accounting.posting_windows import chain_digest
from dotmac_accounting.service import (
    create_account,
    create_account_category,
    create_fiscal_period,
    create_fiscal_year,
    open_period,
)
from dotmac_kernel import setting_domains
from dotmac_kernel import settings_resolver as sr
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.setting_domains import SettingDomainRegistry, install_setting_domains
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.test_accounting_posted_content import migrated_finance
from tests.unit.test_accounting_posting_contract import BILLING_CATALOGUE
from tests.unit.test_accounting_posting_engine import (
    _opening,
    _other_partition,
    invoice,
    reverse_of,
)

__all__ = ["migrated_finance"]

NOW = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)


class _Tax:
    def is_known_tax_key(self, db: Any, tenant_id: Any, value: str) -> bool:
        return True


class _Projection:
    def unprojected_facts(self, db: Any, scope: Any, owner: str) -> list[Any]:
        return []


class _Seals:
    def __call__(self, db: Any, scope: Any, *, window_ref: str) -> None:
        return None  # unsealed: the test pushes the statement itself


@pytest.fixture
def specs() -> Iterator[None]:
    previous = setting_domains._active_registry  # restore: later tests need it
    install_setting_domains(SettingDomainRegistry([("accounting", str(DOMAIN))]))
    registered = posting_setting_specs(["billing"])
    sr.register_specs(registered)
    yield
    setting_domains._active_registry = previous
    for spec in registered:  # the registry is process-global: leave it as found
        sr._REGISTRY.pop((spec.domain, spec.key), None)


def _registry() -> RoleCatalogueRegistry:
    registry = RoleCatalogueRegistry()
    registry.register(RoleCatalogue.from_data(BILLING_CATALOGUE))
    return registry


_n = iter(range(1_000_000))


def _key(prefix: str) -> str:
    return f"{prefix}:{next(_n)}"


def _seed_tenant(
    admin_url: str, app_url: str, *, opening_items: str, enable: bool = True
) -> tuple[uuid.UUID, dict]:
    """A tenant seeded ENTIRELY as ``app_user`` under FORCE RLS: only the tenant
    row itself (a platform table) is inserted by the owner. The chart,
    ``create_fiscal_year`` (the a3 regression: its tenant lock used to need UPDATE
    on ``public.tenants``), the frozen settings, the rules and the enable command
    all run with the application role's real privileges."""
    engine = create_engine(admin_url)
    tenant = uuid.uuid4()
    scope = TenantScope(tenant)
    ids: dict[str, str] = {}
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO public.tenants (id,slug,name) VALUES (:i,:s,'Engine')"),
            {"i": tenant, "s": tenant.hex},
        )
    engine.dispose()
    app = create_engine(app_url)
    with _as_app(app, tenant) as db:
        cats = {
            cls: create_account_category(
                db,
                scope=scope,
                command=CreateAccountCategory(cls.value[:3], cls.value, cls),
            )
            for cls in (
                AccountClass.ASSET,
                AccountClass.LIABILITY,
                AccountClass.REVENUE,
            )
        }
        for name, code, cls, normal in (
            ("ar", "1400", AccountClass.ASSET, NormalBalance.DEBIT),
            ("ts", "1440", AccountClass.LIABILITY, NormalBalance.CREDIT),
            ("rev", "4000", AccountClass.REVENUE, NormalBalance.CREDIT),
        ):
            ids[name] = str(
                create_account(
                    db,
                    scope=scope,
                    command=CreateAccount(
                        code,
                        code,
                        cats[cls].id,
                        AccountKind.POSTING,
                        normal,
                        posting_allowed=True,
                    ),
                ).id
            )
        year = create_fiscal_year(
            db,
            scope=scope,
            command=CreateFiscalYear(
                "fy26", "FY26", date(2026, 1, 1), date(2026, 12, 31)
            ),
        )
        period = create_fiscal_period(
            db,
            scope=scope,
            command=CreateFiscalPeriod(
                year.id, 12, "Dec", date(2026, 12, 1), date(2026, 12, 31)
            ),
        )
        open_period(
            db, scope=scope, period_id=period.id, actor_ref="user:c", occurred_at=NOW
        )
        for key, value in (
            ("posting_timezone", "UTC"),
            ("functional_currency", "NGN"),
            ("opening_items", opening_items),
        ):
            set_frozen_posting_setting(
                db,
                scope=scope,
                command=SetFrozenPostingSetting(key, value, "setup", "user:finance"),
                catalogues=_registry(),
                idempotency_key=_key("frozen"),
                idempotency_expires_at=None,
            )
        _save_rules(db, scope, ids)
        if enable:
            set_posting_enabled(
                db,
                scope=scope,
                command=SetPostingEnabled("billing", True, "go", "user:finance"),
                catalogues=_registry(),
                projection=_Projection(),
                seal_sources={"billing": _Seals()},
                idempotency_key=_key("enable"),
                idempotency_expires_at=None,
            )
    app.dispose()
    return tenant, ids


def _save_rules(db: Session, scope: TenantScope, ids: dict, *, revenue: bool = True):
    rules: dict[str, Any] = {
        "receivable": ids["ar"],
        "output_tax_settled": {"tax_code_id": {"vat-std": ids["ts"]}},
    }
    if revenue:
        rules["revenue"] = {"revenue_class": {"*": ids["rev"]}}
    save_posting_rules(
        db,
        scope=scope,
        command=SavePostingRules("billing", rules, "map", "user:finance"),
        catalogues=_registry(),
        tax_keys=_Tax(),
        idempotency_key=_key("rules"),
        idempotency_expires_at=None,
    )


def _rules(app_url: str, tenant: uuid.UUID, ids: dict, *, revenue: bool) -> None:
    engine = create_engine(app_url)
    with _as_app(engine, tenant) as db:
        _save_rules(db, TenantScope(tenant), ids, revenue=revenue)
    engine.dispose()


@contextmanager
def _as_app(app_engine: Any, tenant: uuid.UUID) -> Iterator[Session]:
    """One application transaction as ``app_user`` with the tenant set."""
    with Session(app_engine) as db, db.begin():
        db.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(tenant)},
        )
        yield db


def _assert_least_privilege(app_engine: Any, tenant: uuid.UUID) -> None:
    """The canary only means something if the role is NOT able to bypass RLS."""
    with _as_app(app_engine, tenant) as db:
        superuser, bypass = db.execute(
            text(
                "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname=current_user"
            )
        ).one()
        owner = db.scalar(
            text(
                "SELECT tableowner FROM pg_tables WHERE schemaname='mod_accounting' "
                "AND tablename='posting_intake_rows'"
            )
        )
        assert (superuser, bypass) == (False, False)
        assert db.scalar(text("SELECT current_user")) != owner


class _Runner:
    def __init__(self, app_engine: Any, tenant: uuid.UUID, clock: list[datetime]):
        self.app, self.tenant, self.clock = app_engine, tenant, clock
        self.health = RecordingHealthSink()
        self.seal_sources = {"billing": _Seals()}

    def runtime(self) -> PostingRuntime:
        return PostingRuntime(
            catalogues=_registry(),
            health=self.health,
            clock=lambda: self.clock[0],
            seal_sources=self.seal_sources,
        )

    def receive(self, payload: dict) -> Any:
        with _as_app(self.app, self.tenant) as db:
            return receive(db, TenantScope(self.tenant), self.runtime(), payload)

    def retry(self) -> int:
        with _as_app(self.app, self.tenant) as db:
            return retry_due(db, TenantScope(self.tenant), self.runtime())

    def seal(self, summary: OpeningSealSummary) -> WindowState:
        with _as_app(self.app, self.tenant) as db:
            return record_opening_seal(
                db,
                TenantScope(self.tenant),
                self.runtime(),
                owner="billing",
                seal=summary,
            )

    def row(self, document_id: str) -> dict[str, Any]:
        with _as_app(self.app, self.tenant) as db:
            row = db.scalar(
                select(PostingIntakeRow).where(
                    PostingIntakeRow.document_id == document_id
                )
            )
            assert row is not None, document_id
            return {
                "state": row.state,
                "waiting": row.waiting_reason,
                "journal": row.journal_id,
                "attempts": row.attempts,
                "next": row.next_attempt_at,
            }

    def count(self, model: Any) -> int:
        with _as_app(self.app, self.tenant) as db:
            return int(db.scalar(select(func.count()).select_from(model)) or 0)


def test_engine_end_to_end_under_force_rls(migrated_finance, specs) -> None:
    admin_url, app_url = migrated_finance
    tenant, ids = _seed_tenant(admin_url, app_url, opening_items="clearing")
    other, _ = _seed_tenant(admin_url, app_url, opening_items="carried")
    app = create_engine(app_url)
    _assert_least_privilege(app, tenant)
    clock = [NOW]
    a = _Runner(app, tenant, clock)

    # receive -> post, as the non-owner role
    first = invoice("p1", "1")
    posted = a.receive(first)
    assert posted.state is IntakeState.POSTED and posted.journal_id is not None
    assert a.row("p1")["state"] == "posted"

    # replay: the same consequence is recognised, nothing is posted twice
    again = a.receive(first)
    assert again.replay and again.state is IntakeState.POSTED
    assert a.count(JournalEntry) == 1

    # a different digest under the same identity is a recorded conflict
    other_digest = invoice("p1", "1", committed_at="2026-12-01T10:00:09.000000Z")
    a.receive(other_digest)
    assert a.count(PostingIntakeConflict) == 1
    assert a.row("p1")["state"] == "posted"

    # release-followers + reversal: the reversal arrives BEFORE its predecessor and
    # waits; the predecessor's arrival posts it through reverse_journal (the
    # ac_0005 posted-guard reversal arm, under the column-limited grants)
    q = invoice("q1", "2", occurred="2026-12-02T10:00:00.000000Z")
    early = a.receive(reverse_of(q, "r1", "3"))
    assert early.waiting_reason is WaitingReason.PREDECESSOR_PENDING
    a.receive(q)
    assert a.row("q1")["state"] == "posted"
    assert a.row("r1")["state"] == "posted"
    with _as_app(app, tenant) as db:
        original = db.get(JournalEntry, a.row("q1")["journal"])
        reversal = db.get(JournalEntry, a.row("r1")["journal"])
        assert original.status is JournalStatus.REVERSED
        assert reversal.reverses_journal_id == original.id

    # one row poisoned while a second partition still posts: a trigger exception
    # inside a savepoint is rolled back, then the backoff UPDATE succeeds
    _rules(app_url, tenant, ids, revenue=False)
    a.receive(invoice("bad", "4", occurred="2026-12-03T10:00:00.000000Z"))
    a.receive(_other_partition("good", "5", "acct-0009"))
    assert a.row("bad")["waiting"] == "account_unmapped"
    _rules(app_url, tenant, ids, revenue=True)
    owner = create_engine(admin_url)
    with owner.begin() as conn:
        conn.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(tenant)},
        )
        conn.execute(
            text(
                "ALTER TABLE mod_accounting.posting_intake_rows "
                "DISABLE TRIGGER posting_intake_rows_guard"
            )
        )
        conn.execute(
            text(
                "UPDATE mod_accounting.posting_intake_rows "
                "SET payload='{\"corrupt\": true}'::jsonb WHERE document_id='bad'"
            )
        )
        conn.execute(
            text(
                "ALTER TABLE mod_accounting.posting_intake_rows "
                "ENABLE TRIGGER posting_intake_rows_guard"
            )
        )
    owner.dispose()
    clock[0] = NOW + timedelta(minutes=10)
    assert a.retry() == 1  # the pass survives; the healthy partition posts
    assert a.row("good")["state"] == "posted"
    bad = a.row("bad")
    assert bad["state"] == "waiting" and bad["attempts"] >= 2 and bad["next"]
    assert ObservationCode.ROW_ERROR.value in a.health.codes()

    # the column-limited grants refuse evidence columns outright, and a trigger
    # exception inside a savepoint leaves the transaction usable
    with _as_app(app, tenant) as db:
        with pytest.raises(DBAPIError, match="permission denied"):
            with conflict_savepoint(db):
                db.execute(
                    text(
                        "UPDATE mod_accounting.posting_intake_rows "
                        "SET consequence_digest=:d WHERE document_id='p1'"
                    ),
                    {"d": "e" * 64},
                )
        with pytest.raises(DBAPIError, match="terminal"):  # a granted column
            with conflict_savepoint(db):
                db.execute(
                    text(
                        "UPDATE mod_accounting.posting_intake_rows "
                        "SET state='waiting',waiting_reason='account_unmapped' "
                        "WHERE document_id='p1'"
                    )
                )
        assert db.scalar(select(func.count()).select_from(PostingIntakeRow)) == 5

    # tenant isolation: the other tenant sees none of it, and cannot write into
    # this tenant's rows (RLS WITH CHECK)
    b = _Runner(app, other, clock)
    for model in (
        PostingIntakeRow,
        JournalEntry,
        PostingIntakeConflict,
        PostingOpeningSeal,
    ):
        assert b.count(model) == 0
    with _as_app(app, other) as db:
        hidden = db.execute(
            text(
                "UPDATE mod_accounting.posting_intake_rows SET attempts=99 "
                "WHERE tenant_id=:t"
            ),
            {"t": tenant},
        )
        assert hidden.rowcount == 0  # the rows are invisible to this tenant
        with pytest.raises(DBAPIError):  # and WITH CHECK refuses a foreign insert
            with conflict_savepoint(db):
                db.execute(
                    text(
                        "INSERT INTO mod_accounting.posting_intake_conflicts "
                        "(id,tenant_id,owner,subject_kind,document_kind,document_id,"
                        "version,existing_digest,received_digest) VALUES "
                        "(:i,:t,'billing','consequence','k','d','1',:e,:r)"
                    ),
                    {"i": uuid.uuid4(), "t": tenant, "e": "a" * 64, "r": "b" * 64},
                )
    assert a.row("p1")["attempts"] != 99
    app.dispose()


def test_opening_seal_reevaluation_under_force_rls(migrated_finance, specs) -> None:
    admin_url, app_url = migrated_finance
    tenant, _ = _seed_tenant(admin_url, app_url, opening_items="carried")
    other, _ = _seed_tenant(admin_url, app_url, opening_items="clearing")
    app = create_engine(app_url)
    _assert_least_privilege(app, tenant)
    b = _Runner(app, tenant, [NOW])
    rows = [_opening("o1", "1", "pre_seal"), _opening("o2", "2", "pre_seal")]
    for payload in rows:
        result = b.receive(payload)
        assert result.waiting_reason is WaitingReason.OPENING_SEAL_PENDING
    count, digest = chain_digest(
        (
            r["sequence"],
            r["source"]["document_id"],
            r["source"]["version"],
            r["source"]["fingerprint"],
        )
        for r in rows
    )
    # a post_seal row is refused at once; the seal releases the pre_seal rows
    after = b.receive(_opening("o9", "9", "post_seal"))
    assert after.refusal_reason is RefusalReason.OPENING_AFTER_SEAL
    state = b.seal(OpeningSealSummary("window-0001", NOW, count, digest, ()))
    assert state == WindowState.RECONCILED
    assert b.row("o1")["state"] == "no_posting"
    assert b.row("o2")["state"] == "no_posting"
    assert b.count(PostingOpeningSeal) == 1
    # a different later statement is a conflict, never an update
    b.seal(OpeningSealSummary("window-0001", NOW, count + 1, digest, ()))
    assert b.count(PostingIntakeConflict) == 1
    # the other tenant has no seal, no rows
    assert _Runner(app, other, [NOW]).count(PostingOpeningSeal) == 0
    assert _Runner(app, other, [NOW]).count(PostingIntakeRow) == 0
    app.dispose()


def _lock_runtime() -> PostingRuntime:
    return PostingRuntime(
        catalogues=_registry(),
        health=RecordingHealthSink(),
        clock=lambda: NOW,
        seal_sources={"billing": _Seals()},
    )


def _frozen(db: Session, tenant: uuid.UUID, key: str, value: str) -> str:
    return set_frozen_posting_setting(
        db,
        scope=TenantScope(tenant),
        command=SetFrozenPostingSetting(key, value, "concurrency", "user:finance"),
        catalogues=_registry(),
        idempotency_key=_key("frozen"),
        idempotency_expires_at=None,
    )


def test_tenant_config_lock_is_shared_for_delivery_exclusive_for_config(
    migrated_finance, specs
) -> None:
    from dotmac_accounting.service import _tenant_lock

    admin_url, app_url = migrated_finance
    tenant, _ = _seed_tenant(admin_url, app_url, opening_items="clearing", enable=False)
    app = create_engine(app_url)
    _assert_least_privilege(app, tenant)

    # two shared holders (two concurrent deliveries) never block each other
    with _as_app(app, tenant) as first, _as_app(app, tenant) as second:
        _tenant_lock(first, tenant, shared=True)
        second.execute(text("SET LOCAL lock_timeout='200ms'"))
        _tenant_lock(second, tenant, shared=True)

    # a configuration command waits for an in-flight delivery (it times out here),
    # and succeeds once the delivery has committed
    with _as_app(app, tenant) as delivery:
        _tenant_lock(delivery, tenant, shared=True)
        with pytest.raises(DBAPIError, match="lock timeout"):
            with _as_app(app, tenant) as config:
                config.execute(text("SET LOCAL lock_timeout='200ms'"))
                _frozen(config, tenant, "history_floor", "2001-01-01")
    with _as_app(app, tenant) as config:
        config.execute(text("SET LOCAL lock_timeout='200ms'"))
        assert _frozen(config, tenant, "history_floor", "2001-01-01") == "2001-01-01"

    # and a delivery waits for a configuration command in turn
    with _as_app(app, tenant) as config:
        _tenant_lock(config, tenant)
        with pytest.raises(DBAPIError, match="lock timeout"):
            with _as_app(app, tenant) as delivery:
                delivery.execute(text("SET LOCAL lock_timeout='200ms'"))
                _tenant_lock(delivery, tenant, shared=True)

    # the REAL receive, as app_user: it times out while an exclusive lock is held
    # (no row is created) and succeeds once the configuration command committed
    payload = invoice("lk1", "1")
    with _as_app(app, tenant) as config:
        _tenant_lock(config, tenant)
        with pytest.raises(DBAPIError, match="lock timeout"):
            with _as_app(app, tenant) as delivery:
                delivery.execute(text("SET LOCAL lock_timeout='200ms'"))
                receive(delivery, TenantScope(tenant), _lock_runtime(), payload)
    with _as_app(app, tenant) as delivery:
        delivery.execute(text("SET LOCAL lock_timeout='200ms'"))
        with pytest.raises(IntakeNotEnabled):  # the lock is free; owner not enabled
            receive(delivery, TenantScope(tenant), _lock_runtime(), payload)
    with _as_app(app, tenant) as config:
        set_posting_enabled(
            config,
            scope=TenantScope(tenant),
            command=SetPostingEnabled("billing", True, "go", "user:finance"),
            catalogues=_registry(),
            projection=_Projection(),
            seal_sources={"billing": _Seals()},
            idempotency_key=_key("enable"),
            idempotency_expires_at=None,
        )
    with _as_app(app, tenant) as delivery:
        delivery.execute(text("SET LOCAL lock_timeout='200ms'"))
        result = receive(delivery, TenantScope(tenant), _lock_runtime(), payload)
    assert result.state is IntakeState.POSTED
    app.dispose()
