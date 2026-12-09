"""Accounting 0.1.0a4: governed posting-rule and output-VAT-timing commands."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from dotmac_accounting import models
from dotmac_accounting.contracts import (
    AccountClass,
    AccountKind,
    CreateAccount,
    CreateAccountCategory,
    CreateFiscalPeriod,
    CreateFiscalYear,
    CreateJournal,
    JournalKind,
    JournalLineInput,
    NormalBalance,
    PostingConfigRefused,
    SavePostingRules,
    ScheduleOutputTaxTiming,
    SourceIdentity,
    WithdrawOutputTaxTiming,
)
from dotmac_accounting.models import PostingIntakeRow
from dotmac_accounting.posting_catalogue import RoleCatalogue, RoleCatalogueRegistry
from dotmac_accounting.posting_config import (
    rules_approval_reference,
    save_posting_rules,
    schedule_output_tax_timing,
    withdraw_output_tax_timing,
)
from dotmac_accounting.posting_settings import (
    DOMAIN,
    OUTPUT_TAX_TIMING,
    RULES_DUAL_CONTROL,
    posting_setting_specs,
    rules_spec,
)
from dotmac_accounting.service import (
    create_account,
    create_account_category,
    create_fiscal_period,
    create_fiscal_year,
    create_journal,
    open_period,
    post_journal,
)
from dotmac_kernel import settings_resolver as sr
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.idempotency_models import IdempotencyRecord
from dotmac_kernel.models import Tenant
from dotmac_kernel.setting_domains import SettingDomainRegistry, install_setting_domains
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_models import DomainSetting, DomainSettingHistory
from dotmac_kernel.settings_resolver import resolve, upsert_by_key
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from tests.unit.test_accounting_posting_contract import BILLING_CATALOGUE

TENANT = uuid.uuid4()
NOW = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)


class FakeTaxDirectory:
    def __init__(self, known: set[str]) -> None:
        self.known = known

    def is_known_tax_key(self, db, tenant_id, value: str) -> bool:
        return value in self.known


@dataclass
class Chart:
    scope: TenantScope
    ids: dict[str, str]
    jan: uuid.UUID
    feb: uuid.UUID


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_accounting": None}},
    )
    Tenant.__table__.create(engine)
    IdempotencyRecord.__table__.create(engine)
    DomainSetting.__table__.create(engine)
    DomainSettingHistory.__table__.create(engine)
    for table_name in models.TABLES:
        models.metadata_table(table_name).create(engine)
    install_setting_domains(SettingDomainRegistry([("accounting", str(DOMAIN))]))
    specs = posting_setting_specs(["billing"])
    sr.register_specs(specs)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="alpha", name="Alpha"))
        session.flush()
        yield session
    for spec in specs:  # the registry is process-global: leave it as found
        del sr._REGISTRY[(spec.domain, spec.key)]
    engine.dispose()


@pytest.fixture
def chart(db: Session) -> Chart:
    scope = TenantScope(TENANT)
    cats = {
        cls: create_account_category(
            db,
            scope=scope,
            command=CreateAccountCategory(cls.value[:3], cls.value, cls),
        )
        for cls in (AccountClass.ASSET, AccountClass.LIABILITY, AccountClass.REVENUE)
    }

    def account(code, cls, normal, *, posting=True):
        row = create_account(
            db,
            scope=scope,
            command=CreateAccount(
                code,
                code,
                cats[cls].id,
                AccountKind.POSTING if posting else AccountKind.CONTROL,
                normal,
                posting_allowed=posting,
            ),
        )
        return str(row.id)

    ids = {
        "ar": account("1400", AccountClass.ASSET, NormalBalance.DEBIT),
        "wht": account("1420", AccountClass.ASSET, NormalBalance.DEBIT),
        "tu": account("1455", AccountClass.LIABILITY, NormalBalance.CREDIT),
        "ts": account("1440", AccountClass.LIABILITY, NormalBalance.CREDIT),
        "payable": account("2110", AccountClass.LIABILITY, NormalBalance.CREDIT),
        "rev": account("4000", AccountClass.REVENUE, NormalBalance.CREDIT),
        "control": account(
            "1999", AccountClass.ASSET, NormalBalance.DEBIT, posting=False
        ),
    }
    y26 = create_fiscal_year(
        db,
        scope=scope,
        command=CreateFiscalYear("fy26", "FY26", date(2026, 1, 1), date(2026, 12, 31)),
    )
    dec = create_fiscal_period(
        db,
        scope=scope,
        command=CreateFiscalPeriod(
            y26.id, 12, "Dec", date(2026, 12, 1), date(2026, 12, 31)
        ),
    )
    open_period(db, scope=scope, period_id=dec.id, actor_ref="user:c", occurred_at=NOW)
    y27 = create_fiscal_year(
        db,
        scope=scope,
        command=CreateFiscalYear("fy27", "FY27", date(2027, 1, 1), date(2027, 12, 31)),
    )
    jan = create_fiscal_period(
        db,
        scope=scope,
        command=CreateFiscalPeriod(
            y27.id, 1, "Jan", date(2027, 1, 1), date(2027, 1, 31)
        ),
    )
    feb = create_fiscal_period(
        db,
        scope=scope,
        command=CreateFiscalPeriod(
            y27.id, 2, "Feb", date(2027, 2, 1), date(2027, 2, 28)
        ),
    )
    return Chart(scope, ids, jan.id, feb.id)


def _registry() -> RoleCatalogueRegistry:
    registry = RoleCatalogueRegistry()
    registry.register(RoleCatalogue.from_data(BILLING_CATALOGUE))
    return registry


TAX = FakeTaxDirectory({"vat-std", "wht-a", "stamp"})
_n = iter(range(10_000))


def _save(db, chart, rules, **kw):
    return save_posting_rules(
        db,
        scope=chart.scope,
        command=SavePostingRules("billing", rules, "initial map", "user:finance"),
        catalogues=_registry(),
        tax_keys=kw.get("tax", TAX),
        idempotency_key=kw.get("key", f"save:{next(_n)}"),
        idempotency_expires_at=None,
    )


def _schedule(db, chart, day, timing, rules=None, key=None):
    return schedule_output_tax_timing(
        db,
        scope=chart.scope,
        command=ScheduleOutputTaxTiming(
            day, timing, "cash basis", "user:finance", rules=rules
        ),
        catalogues=_registry(),
        tax_keys=TAX,
        idempotency_key=key or f"sched:{next(_n)}",
        idempotency_expires_at=None,
    )


def _timing(db):
    return resolve(db, OUTPUT_TAX_TIMING, scope=SettingScope.tenant(TENANT))


def _refused(code, fn, *args, **kw):
    with pytest.raises(PostingConfigRefused) as exc:
        fn(*args, **kw)
    assert exc.value.code == code, exc.value


def test_save_rules_writes_history_and_returns_the_journal_reference(db, chart) -> None:
    rules = {
        "receivable": {"*": chart.ids["ar"]},
        "revenue": {"*": chart.ids["rev"]},
        "withholding_receivable": {"wht-a": chart.ids["wht"], "stamp": chart.ids["ar"]},
    }
    ref = _save(db, chart, rules, key="k1")
    assert ref == rules_approval_reference("billing", rules)
    assert ref.startswith("posting_rules:billing@") and len(ref.split("@")[1]) == 12
    stored = resolve(db, rules_spec("billing"), scope=SettingScope.tenant(TENANT))
    assert stored == rules
    assert _save(db, chart, rules, key="k1") == ref  # replay
    history = db.scalars(select(DomainSettingHistory)).all()
    assert len(history) == 1 and "[actor=user:finance]" in history[0].change_reason


def test_withholding_cannot_map_to_a_liability_or_wildcard(db, chart) -> None:
    _refused(
        "account_class_not_allowed",
        _save,
        db,
        chart,
        {"withholding_receivable": {"wht-a": chart.ids["payable"]}},
    )
    _refused(
        "wildcard_not_allowed",
        _save,
        db,
        chart,
        {"withholding_receivable": {"*": chart.ids["wht"]}},
    )


def test_other_save_refusals(db, chart) -> None:
    _refused(
        "role_not_in_catalogue", _save, db, chart, {"mystery": {"*": chart.ids["ar"]}}
    )
    _refused(
        "unknown_tax_code",
        _save,
        db,
        chart,
        {"withholding_receivable": {"nope": chart.ids["wht"]}},
    )
    _refused(
        "account_not_postable",
        _save,
        db,
        chart,
        {"receivable": {"*": chart.ids["control"]}},
    )
    _refused(
        "account_not_found", _save, db, chart, {"receivable": {"*": str(uuid.uuid4())}}
    )
    _refused(
        "rule_key_invalid", _save, db, chart, {"receivable": {"x": chart.ids["ar"]}}
    )
    _refused(
        "account_class_not_allowed",
        _save,
        db,
        chart,
        {"revenue": {"*": chart.ids["ar"]}},
    )
    # nothing was written by any refusal
    assert not db.scalars(select(DomainSettingHistory)).all()


def test_tu_mapping_is_refused_while_every_timing_row_is_at_issue(db, chart) -> None:
    _refused(
        "tu_mapping_without_settlement_timing",
        _save,
        db,
        chart,
        {"output_tax_unsettled": {"vat-std": chart.ids["tu"]}},
    )
    _save(db, chart, {"output_tax_settled": {"vat-std": chart.ids["ts"]}})


def test_dual_control_on_refuses_closed(db, chart) -> None:
    upsert_by_key(db, DOMAIN, RULES_DUAL_CONTROL.key, True, tenant_id=TENANT)
    _refused(
        "dual_control_mechanism_undecided",
        _save,
        db,
        chart,
        {"receivable": {"*": chart.ids["ar"]}},
    )
    _refused(
        "dual_control_mechanism_undecided",
        _schedule,
        db,
        chart,
        date(2027, 1, 1),
        "on_settlement",
    )


def test_schedule_requires_a_future_period_start(db, chart) -> None:
    for day in (
        date(2027, 1, 15),
        date(2026, 12, 1),
        date(2027, 3, 1),
        date(2026, 6, 1),
    ):
        _refused(
            "tax_timing_not_future_period_start", _schedule, db, chart, day, "at_issue"
        )
    assert _timing(db) == [{"effective_from": "2000-01-01", "timing": "at_issue"}]


def test_switch_to_settlement_needs_distinct_tu_and_ts_mapping(db, chart) -> None:
    # nothing mapped yet: vacuously consistent (the intake would wait unmapped)
    _save(db, chart, {"output_tax_settled": {"vat-std": chart.ids["ts"]}})
    _refused(
        "tax_timing_mapping_conflict",
        _schedule,
        db,
        chart,
        date(2027, 1, 1),
        "on_settlement",
    )
    same = {
        "billing": {
            "output_tax_settled": {"vat-std": chart.ids["ts"]},
            "output_tax_unsettled": {"vat-std": chart.ids["ts"]},
        }
    }
    _refused(
        "tax_timing_mapping_conflict",
        _schedule,
        db,
        chart,
        date(2027, 1, 1),
        "on_settlement",
        same,
    )
    good = {
        "billing": {
            "output_tax_settled": {"vat-std": chart.ids["ts"]},
            "output_tax_unsettled": {"vat-std": chart.ids["tu"]},
        }
    }
    rows = _schedule(db, chart, date(2027, 1, 1), "on_settlement", good, key="s1")
    assert rows[-1] == {"effective_from": "2027-01-01", "timing": "on_settlement"}
    assert _timing(db) == rows
    assert (
        resolve(db, rules_spec("billing"), scope=SettingScope.tenant(TENANT))
        == good["billing"]
    )
    assert (
        _schedule(db, chart, date(2027, 1, 1), "on_settlement", good, key="s1") == rows
    )  # replay
    # once a row is on_settlement a TU mapping equal to its TS is refused at save
    _refused(
        "tax_timing_mapping_conflict",
        _save,
        db,
        chart,
        {
            "output_tax_settled": {"vat-std": chart.ids["ts"]},
            "output_tax_unsettled": {"vat-std": chart.ids["ts"]},
        },
    )
    # appended rows must come strictly after the latest one
    _refused(
        "tax_timing_not_future_period_start",
        _schedule,
        db,
        chart,
        date(2027, 1, 1),
        "at_issue",
    )


def test_posted_or_waiting_business_dates_block_the_effective_date(db, chart) -> None:
    db.add(
        PostingIntakeRow(
            tenant_id=TENANT,
            owner="billing",
            document_kind="accounting_fact",
            document_id="f1",
            version="1",
            source_fingerprint="a" * 64,
            consequence_digest="b" * 64,
            partition_key="p",
            sequence=["1"],
            occurred_at=NOW,
            committed_at=NOW,
            business_date=date(2027, 1, 20),
            currency="NGN",
            minor_units=2,
            disposition="post",
            payload={},
            state="waiting",
            waiting_reason="account_unmapped",
        )
    )
    db.flush()
    _refused(
        "tax_timing_not_future_period_start",
        _schedule,
        db,
        chart,
        date(2027, 1, 1),
        "at_issue",
    )
    rows = _schedule(db, chart, date(2027, 2, 1), "at_issue")
    assert rows[-1]["effective_from"] == "2027-02-01"


def test_withdraw_only_scheduled_rows_in_future_periods(db, chart) -> None:
    good = {
        "billing": {
            "output_tax_settled": {"vat-std": chart.ids["ts"]},
            "output_tax_unsettled": {"vat-std": chart.ids["tu"]},
        }
    }
    _schedule(db, chart, date(2027, 1, 1), "on_settlement", good)
    cmd = WithdrawOutputTaxTiming
    kwargs = {"catalogues": _registry(), "idempotency_expires_at": None}
    _refused(
        "tax_timing_not_withdrawable",
        withdraw_output_tax_timing,
        db,
        scope=chart.scope,
        command=cmd(date(2000, 1, 1), "no", "user:f"),
        idempotency_key="w0",
        **kwargs,
    )
    # opening the period makes the row immutable history
    open_period(
        db, scope=chart.scope, period_id=chart.jan, actor_ref="u", occurred_at=NOW
    )
    _refused(
        "tax_timing_not_withdrawable",
        withdraw_output_tax_timing,
        db,
        scope=chart.scope,
        command=cmd(date(2027, 1, 1), "no", "user:f"),
        idempotency_key="w1",
        **kwargs,
    )
    _schedule(db, chart, date(2027, 2, 1), "at_issue")
    rows = withdraw_output_tax_timing(
        db,
        scope=chart.scope,
        command=cmd(date(2027, 2, 1), "changed mind", "user:f"),
        idempotency_key="w2",
        **kwargs,
    )
    assert [r["effective_from"] for r in rows] == ["2000-01-01", "2027-01-01"]


def test_repointing_a_deferred_account_with_a_balance_is_refused(db, chart) -> None:
    good = {
        "billing": {
            "output_tax_settled": {"vat-std": chart.ids["ts"]},
            "output_tax_unsettled": {"vat-std": chart.ids["tu"]},
        }
    }
    _schedule(db, chart, date(2027, 1, 1), "on_settlement", good)
    journal = create_journal(
        db,
        scope=chart.scope,
        command=CreateJournal(
            number="J1",
            kind=JournalKind.STANDARD,
            entry_date=date(2026, 12, 9),
            posting_date=date(2026, 12, 9),
            currency_code="NGN",
            exchange_rate=Decimal("1"),
            description="vat deferred",
            source=SourceIdentity("t", "k", "1", "1", "a" * 64),
            lines=(
                JournalLineInput(uuid.UUID(chart.ids["ar"]), debit=Decimal("107.5")),
                JournalLineInput(uuid.UUID(chart.ids["rev"]), credit=Decimal("100")),
                JournalLineInput(uuid.UUID(chart.ids["tu"]), credit=Decimal("7.5")),
            ),
        ),
        idempotency_key="j1",
        idempotency_expires_at=None,
        recorded_at=NOW,
    )
    post_journal(
        db,
        scope=chart.scope,
        journal_id=journal.id,
        approval_reference="a",
        posted_by="u",
        idempotency_key="p1",
        idempotency_expires_at=None,
        posted_at=NOW,
    )
    moved = {
        "output_tax_settled": {"vat-std": chart.ids["ts"]},
        "output_tax_unsettled": {"vat-std": chart.ids["payable"]},
    }
    _refused("deferred_tax_balance_open", _save, db, chart, moved)
    removed = {"output_tax_settled": {"vat-std": chart.ids["ts"]}}
    _refused("tax_timing_mapping_conflict", _save, db, chart, removed)
