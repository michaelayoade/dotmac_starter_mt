"""Accounting 0.1.0a4 (GAP-7 A2): the posting-intake engine.

SQLite unit tests of the engine logic. The database-trigger properties (terminal
states, the reversal-journal guard, seals, conflicts) are proved against
PostgreSQL in ``test_accounting_posting_intake_postgres.py`` on hosted CI.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from dotmac_accounting import models
from dotmac_accounting.contracts import (
    CloseCheck,
    CreateJournal,
    IntakeNotEnabled,
    JournalKind,
    JournalLineInput,
    JournalStatus,
    PeriodCloseEvidence,
    PostingConfigRefused,
    PostingIntakeIncomplete,
    PostInReopenedPeriod,
    SavePostingRules,
    SetFrozenPostingSetting,
    SetOutputTaxTimingBaseline,
    SetPostingEnabled,
    SourceIdentity,
)
from dotmac_accounting.models import (
    JournalEntry,
    PostingIntakeConflict,
    PostingIntakeRow,
    PostingIntakeWindow,
)
from dotmac_accounting.posting_config import (
    save_posting_rules,
    set_output_tax_timing_baseline,
)
from dotmac_accounting.posting_conformance import logical_vectors
from dotmac_accounting.posting_contract import (
    ContractViolation,
    IntakeState,
    OpeningSealSummary,
    PostingIntake,
    RefusalReason,
    WaitingReason,
    WindowState,
    WindowSummary,
    seal_payload,
)
from dotmac_accounting.posting_enable import (
    set_frozen_posting_setting,
    set_posting_enabled,
)
from dotmac_accounting.posting_engine import (
    PostingEngine,
    idempotency_key,
    intake_status,
    journal_number,
    post_in_reopened_period,
    preview,
    receive,
    retry_due,
)
from dotmac_accounting.posting_health import ObservationCode, RecordingHealthSink
from dotmac_accounting.posting_jobs import (
    POSTING_JOBS,
    PostingRuntimeNotBound,
    bind_posting_runtime,
    rescan_windows,
    rescan_windows_job,
    retry_waiting_job,
    unbind_posting_runtime,
)
from dotmac_accounting.posting_runtime import PostingRuntime, UnprojectedFact
from dotmac_accounting.posting_settings import CLOSED_PERIOD_POLICY, DOMAIN
from dotmac_accounting.posting_windows import chain_digest
from dotmac_accounting.service import (
    open_period,
    reopen_period,
    soft_close_period,
)
from dotmac_kernel.jobs import resolve_job_handler
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import SettingChangeContext, upsert_by_key
from sqlalchemy import func, select

from tests.unit.test_accounting_posting_config import (
    NOW,
    TAX,
    TENANT,
    Chart,
    _registry,
    chart,
    db,
)

__all__ = ["chart", "db"]  # fixtures re-exported for pytest

_n = iter(range(100_000))


def _key(prefix: str) -> str:
    return f"{prefix}:{next(_n)}"


class FakeProjection:
    def __init__(self, facts: list[UnprojectedFact] | None = None) -> None:
        self.facts = facts or []

    def unprojected_facts(self, db, scope, owner):
        return list(self.facts)


class FakeSeals:
    def __init__(self) -> None:
        self.by_ref: dict[str, OpeningSealSummary] = {}
        self.calls = 0

    def __call__(self, db, scope, *, window_ref):
        self.calls += 1
        return self.by_ref.get(window_ref)


class FakeSummaries:
    def __init__(self, by_day: dict[date, WindowSummary] | None = None) -> None:
        self.by_day = by_day
        self.calls: list[date] = []

    def __call__(self, db, scope, *, window_date):
        day = window_date
        self.calls.append(day)
        if self.by_day is None:  # every day is empty at the producer
            return WindowSummary(day, 0, "0" * 64)
        return self.by_day.get(day)


@dataclass
class Env:
    db: Any
    chart: Chart
    health: RecordingHealthSink
    clock: list[datetime] = field(default_factory=lambda: [NOW])
    window_sources: dict[str, Any] = field(default_factory=dict)
    seal_sources: dict[str, Any] = field(default_factory=dict)

    @property
    def scope(self):
        return self.chart.scope

    @property
    def rt(self) -> PostingRuntime:
        return PostingRuntime(
            catalogues=_registry(),
            health=self.health,
            clock=lambda: self.clock[0],
            window_sources=self.window_sources,
            seal_sources=self.seal_sources,
        )

    def rules(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        ids = self.chart.ids
        rules: dict[str, Any] = {
            "receivable": ids["ar"],
            "revenue": {"revenue_class": {"*": ids["rev"]}},
            "output_tax_settled": {"tax_code_id": {"vat-std": ids["ts"]}},
        }
        rules.update(extra or {})
        return rules

    def save_rules(self, rules: dict[str, Any]) -> None:
        save_posting_rules(
            self.db,
            scope=self.scope,
            command=SavePostingRules("billing", rules, "map", "user:finance"),
            catalogues=_registry(),
            tax_keys=TAX,
            idempotency_key=_key("rules"),
            idempotency_expires_at=None,
        )

    def frozen(self, key: str, value: str) -> None:
        set_frozen_posting_setting(
            self.db,
            scope=self.scope,
            command=SetFrozenPostingSetting(key, value, "setup", "user:finance"),
            catalogues=_registry(),
            idempotency_key=_key("frozen"),
            idempotency_expires_at=None,
        )

    def enable(self, facts: list[UnprojectedFact] | None = None, value: bool = True):
        return set_posting_enabled(
            self.db,
            scope=self.scope,
            command=SetPostingEnabled("billing", value, "go", "user:finance"),
            catalogues=_registry(),
            projection=FakeProjection(facts),
            seal_sources=self.seal_sources,
            idempotency_key=_key("enable"),
            idempotency_expires_at=None,
        )

    def receive(self, payload):
        return receive(self.db, self.scope, self.rt, payload)

    def retry(self) -> int:
        return retry_due(self.db, self.scope, self.rt)

    def count(self, model) -> int:
        return self.db.scalar(select(func.count()).select_from(model))

    def row(self, document_id: str) -> PostingIntakeRow:
        return self.db.scalar(
            select(PostingIntakeRow).where(PostingIntakeRow.document_id == document_id)
        )


@pytest.fixture
def env(db, chart) -> Env:
    e = Env(db, chart, RecordingHealthSink())
    e.frozen("posting_timezone", "UTC")
    e.frozen("functional_currency", "NGN")
    e.frozen("opening_items", "clearing")
    e.save_rules(e.rules())
    e.enable()
    return e


def vec(name: str = "post_invoice", **changes: Any) -> dict[str, Any]:
    logical = copy.deepcopy(logical_vectors()[name])
    for key, value in changes.items():
        if key in {"document_id", "fingerprint", "version"}:
            logical["source"][key] = value
        else:
            logical[key] = value
    return seal_payload(logical)


def invoice(doc: str, seq: str, *, occurred: str = "2026-12-01T10:00:00.000000Z", **kw):
    return vec(
        document_id=doc,
        fingerprint=(doc.encode().hex() * 64)[:64],
        sequence=[occurred, "acct-0001", "1", seq, doc],
        occurred_at=occurred,
        **kw,
    )


def reverse_of(
    predecessor: dict[str, Any], doc: str, seq: str, *, lines: bool = True
) -> dict[str, Any]:
    logical = copy.deepcopy(predecessor)
    logical.pop("digest")
    logical["reverses"] = copy.deepcopy(predecessor["source"])
    logical["exact_negation"] = True
    logical["source"].update(
        document_id=doc, fingerprint=(doc.encode().hex() * 64)[:64]
    )
    logical["sequence"] = ["2026-12-02T10:00:00.000000Z", "acct-0001", "1", seq, doc]
    logical["occurred_at"] = "2026-12-02T10:00:00.000000Z"
    logical["lines"] = (
        [{**ln, "amount": -ln["amount"]} for ln in predecessor["lines"]]
        if lines
        else []
    )
    return seal_payload(logical)


def codes(env: Env) -> list[str]:
    return env.health.codes()


# ---- exactly once ----------------------------------------------------------------


def test_receive_posts_one_journal_and_replay_is_idempotent(env: Env) -> None:
    payload = invoice("f1", "1")
    result = env.receive(payload)
    assert result.state is IntakeState.POSTED and result.journal_id is not None
    journal = env.db.get(JournalEntry, result.journal_id)
    assert journal.status is JournalStatus.POSTED
    assert (journal.source_owner, journal.source_document_id) == ("billing", "f1")
    assert journal.approval_reference.startswith("posting_rules:billing@")
    assert ";timing@" in journal.approval_reference
    row = env.row("f1")
    assert row.state == "posted" and row.journal_id == journal.id
    assert row.posting_date == date(2026, 12, 1) and row.transfer_suppressed == 0
    # at_issue (the default): the unsettled-tax line posts on the settled account
    assert env.count(models.PostedLedgerLine) == 3

    again = env.receive(payload)
    assert again.replay and again.state is IntakeState.POSTED
    assert env.count(JournalEntry) == 1 and env.count(PostingIntakeRow) == 1


def test_same_identity_with_a_different_digest_is_a_recorded_conflict(env: Env) -> None:
    env.receive(invoice("f1", "1"))
    other = invoice("f1", "1", committed_at="2026-12-01T10:00:09.000000Z")
    result = env.receive(other)
    assert result.refusal_reason is RefusalReason.INTEGRITY_DIGEST_CONFLICT
    assert env.row("f1").state == "posted"  # a posted row is never altered
    assert env.count(PostingIntakeConflict) == 1 and env.count(JournalEntry) == 1
    assert ObservationCode.INTAKE_CONFLICT.value in codes(env)
    env.receive(other)  # redelivery of the same conflicting digest
    assert env.count(PostingIntakeConflict) == 1


def test_conflict_against_a_waiting_row_refuses_it(env: Env) -> None:
    env.save_rules({"receivable": env.chart.ids["ar"]})
    first = env.receive(invoice("f1", "1"))
    assert first.waiting_reason is WaitingReason.ACCOUNT_UNMAPPED
    env.receive(invoice("f1", "1", committed_at="2026-12-01T10:00:09.000000Z"))
    row = env.row("f1")
    assert row.state == "refused"
    assert row.refusal_reason == "integrity_digest_conflict"


def test_disabled_owner_creates_no_row_and_baseline_refuses_when_enabled(
    env: Env,
) -> None:
    env.enable(value=False)
    with pytest.raises(IntakeNotEnabled):
        env.receive(invoice("f1", "1"))
    assert env.count(PostingIntakeRow) == 0
    env.enable()
    with pytest.raises(PostingConfigRefused) as exc:
        set_output_tax_timing_baseline(
            env.db,
            scope=env.scope,
            command=SetOutputTaxTimingBaseline(
                ((date(2000, 1, 1), "at_issue"),), "seed", "user:finance"
            ),
            catalogues=_registry(),
            tax_keys=TAX,
            idempotency_key=_key("base"),
            idempotency_expires_at=None,
        )
    assert exc.value.code == "baseline_not_allowed_owner_enabled"


def test_malformed_payload_creates_no_row_and_is_observed(env: Env) -> None:
    broken = invoice("f1", "1")
    broken["lines"][0]["amount"] += 1
    with pytest.raises(ContractViolation):
        env.receive(broken)
    assert env.count(PostingIntakeRow) == 0
    assert ObservationCode.PAYLOAD_REJECTED.value in codes(env)


# ---- waiting heals, ordering -------------------------------------------------------


def test_unmapped_waits_then_heals_on_retry_after_a_rule_save(env: Env) -> None:
    env.save_rules({"receivable": env.chart.ids["ar"]})
    result = env.receive(invoice("f1", "1"))
    assert result.state is IntakeState.WAITING
    assert env.row("f1").wait_detail["role"] == "revenue"
    env.save_rules(env.rules())  # wakes the waiting row (clears its backoff)
    assert env.row("f1").next_attempt_at is None
    assert env.retry() == 1
    assert env.row("f1").state == "posted"
    assert env.retry() == 0


def test_a_waiting_row_holds_later_rows_of_its_partition_only(env: Env) -> None:
    env.save_rules({"receivable": env.chart.ids["ar"]})
    env.receive(invoice("f1", "1"))
    second = env.receive(invoice("f2", "2", occurred="2026-12-01T11:00:00.000000Z"))
    assert second.waiting_reason is WaitingReason.PREDECESSOR_PENDING
    other = logical_vectors()["no_posting_lane_neutral"]
    other = copy.deepcopy(other)
    other["partition_key"] = "acct-0002"
    other["source"]["document_id"] = "fn"
    assert env.receive(seal_payload(other)).state is IntakeState.NO_POSTING
    env.save_rules(env.rules())
    env.clock[0] = NOW + timedelta(minutes=10)
    assert env.retry() == 2
    assert env.row("f1").state == "posted" and env.row("f2").state == "posted"
    assert env.row("f1").resolved_at <= env.row("f2").resolved_at


def test_a_terminal_row_releases_its_followers_at_once(env: Env) -> None:
    env.save_rules({"receivable": env.chart.ids["ar"]})
    env.receive(invoice("f1", "1"))
    env.receive(invoice("f2", "2", occurred="2026-12-01T11:00:00.000000Z"))
    env.save_rules(env.rules())
    env.clock[0] = NOW + timedelta(minutes=10)
    env.retry()
    assert env.row("f2").state == "posted"


def test_fx_waits_and_is_observed(env: Env) -> None:
    result = env.receive(invoice("f1", "1", currency="USD"))
    assert result.waiting_reason is WaitingReason.FX_UNSUPPORTED
    assert ObservationCode.FX_UNSUPPORTED.value in codes(env)


# ---- integrity refusals ------------------------------------------------------------


def test_integrity_refusals_and_alarm(env: Env) -> None:
    undeclared = invoice("u1", "1")
    logical = copy.deepcopy(undeclared)
    logical.pop("digest")
    logical["lines"][0]["role"] = "mystery"
    assert (
        env.receive(seal_payload(logical)).refusal_reason
        is RefusalReason.UNDECLARED_ROLE
    )

    logical = copy.deepcopy(undeclared)
    logical.pop("digest")
    logical["source"]["document_id"] = "u2"
    logical["lines"][0]["amount"] += 1
    assert env.receive(seal_payload(logical)).refusal_reason is RefusalReason.UNBALANCED

    logical = copy.deepcopy(undeclared)
    logical.pop("digest")
    logical["source"]["document_id"] = "u3"
    logical["lines"][1]["keys"] = []
    assert (
        env.receive(seal_payload(logical)).refusal_reason
        is RefusalReason.ROLE_KEY_MISMATCH
    )

    logical = copy.deepcopy(undeclared)
    logical.pop("digest")
    logical["source"]["document_id"] = "u4"
    logical["minor_units"] = 0
    assert (
        env.receive(seal_payload(logical)).refusal_reason
        is RefusalReason.CURRENCY_INCONSISTENT
    )

    logical = copy.deepcopy(undeclared)
    logical.pop("digest")
    logical["source"]["document_id"] = "u5"
    logical["exchange_rate"] = "2"
    assert (
        env.receive(seal_payload(logical)).refusal_reason
        is RefusalReason.CURRENCY_INCONSISTENT
    )
    assert codes(env).count(ObservationCode.INTAKE_REFUSED.value) == 5
    assert env.count(JournalEntry) == 0


def test_no_posting_is_terminal_and_makes_no_journal(env: Env) -> None:
    result = env.receive(vec("no_posting_lane_neutral"))
    assert result.state is IntakeState.NO_POSTING and env.count(JournalEntry) == 0


# ---- reversal ----------------------------------------------------------------------


def test_exact_negation_uses_reverse_journal(env: Env) -> None:
    original = invoice("f1", "1")
    first = env.receive(original)
    result = env.receive(reverse_of(original, "f2", "2"))
    assert result.state is IntakeState.POSTED
    assert result.journal_id != first.journal_id
    old = env.db.get(JournalEntry, first.journal_id)
    new = env.db.get(JournalEntry, result.journal_id)
    assert old.status is JournalStatus.REVERSED and old.reversal_journal_id == new.id
    assert new.kind is JournalKind.REVERSAL and new.reverses_journal_id == old.id
    assert env.row("f2").journal_id == new.id


def test_negation_lines_must_be_the_swap_of_the_predecessor(env: Env) -> None:
    original = invoice("f1", "1")
    env.receive(original)
    logical = copy.deepcopy(reverse_of(original, "f2", "2"))
    logical.pop("digest")
    logical["lines"][0]["amount"] += 100
    logical["lines"][1]["amount"] -= 100
    result = env.receive(seal_payload(logical))
    assert result.refusal_reason is RefusalReason.NEGATION_MISMATCH
    assert env.count(JournalEntry) == 1


def test_a_consequence_cannot_reverse_itself(env: Env) -> None:
    logical = copy.deepcopy(invoice("f1", "1"))
    logical.pop("digest")
    logical["reverses"] = copy.deepcopy(logical["source"])
    logical["exact_negation"] = True
    logical["lines"] = [{**ln, "amount": -ln["amount"]} for ln in logical["lines"]]
    result = env.receive(seal_payload(logical))
    assert result.refusal_reason is RefusalReason.NEGATION_MISMATCH


def test_empty_line_negation_rules(env: Env) -> None:
    # posted predecessor with matching fingerprint -> reverse_journal
    original = invoice("f1", "1")
    posted = env.receive(original)
    done = env.receive(reverse_of(original, "f2", "2", lines=False))
    assert done.state is IntakeState.POSTED
    assert env.db.get(JournalEntry, posted.journal_id).status is JournalStatus.REVERSED

    # predecessor no_posting -> no_posting
    flat = vec("no_posting_lane_neutral", document_id="n1")
    env.receive(flat)
    skipped = env.receive(reverse_of(flat, "n2", "3", lines=False))
    assert skipped.state is IntakeState.NO_POSTING

    # predecessor pending -> waiting(predecessor_pending)
    env.save_rules({"receivable": env.chart.ids["ar"]})
    pending = invoice("p1", "4", occurred="2026-12-03T10:00:00.000000Z")
    env.receive(pending)
    waiting = env.receive(reverse_of(pending, "p2", "5", lines=False))
    assert waiting.waiting_reason is WaitingReason.PREDECESSOR_PENDING


def test_empty_line_negation_of_an_unknown_or_foreign_predecessor(env: Env) -> None:
    ghost = invoice("g1", "1")
    refused = env.receive(reverse_of(ghost, "g2", "2", lines=False))
    assert refused.refusal_reason is RefusalReason.PREDECESSOR_UNPOSTED

    # a predecessor writer (v2) journaled the identity: reversed through its journal
    prior = invoice("v1", "3")
    src = prior["source"]
    journal = _prior_journal(env, src, posted=True)
    result = env.receive(reverse_of(prior, "v2", "4", lines=False))
    assert result.state is IntakeState.POSTED
    assert env.db.get(JournalEntry, journal.id).status is JournalStatus.REVERSED

    # same identity but another fact digest: not a matching predecessor
    other = invoice("w1", "5")
    _prior_journal(env, other["source"], posted=True, fingerprint="9" * 64)
    refused = env.receive(reverse_of(other, "w2", "6", lines=False))
    assert refused.refusal_reason is RefusalReason.PREDECESSOR_UNPOSTED


def _prior_journal(env: Env, src, *, posted: bool, fingerprint: str | None = None):
    from dotmac_accounting.service import create_journal, post_journal

    ids = env.chart.ids
    journal = create_journal(
        env.db,
        scope=env.scope,
        command=CreateJournal(
            number=f"V2-{src['document_id']}",
            kind=JournalKind.STANDARD,
            entry_date=date(2026, 12, 1),
            posting_date=date(2026, 12, 1),
            currency_code="NGN",
            exchange_rate=Decimal(1),
            description="posted by a predecessor writer",
            source=SourceIdentity(
                src["owner"],
                src["document_kind"],
                src["document_id"],
                src["version"],
                fingerprint or src["fingerprint"],
            ),
            lines=(
                JournalLineInput(UUID(ids["ar"]), debit=Decimal(10)),
                JournalLineInput(UUID(ids["rev"]), credit=Decimal(10)),
            ),
        ),
        idempotency_key=_key("v2c"),
        idempotency_expires_at=None,
        recorded_at=NOW,
    )
    if posted:
        post_journal(
            env.db,
            scope=env.scope,
            journal_id=journal.id,
            approval_reference="v2",
            posted_by="v2",
            idempotency_key=_key("v2p"),
            idempotency_expires_at=None,
            posted_at=NOW,
        )
    return journal


def test_existing_journal_with_the_same_identity_is_adopted_not_reposted(
    env: Env,
) -> None:
    payload = invoice("f1", "1")
    journal = _prior_journal(env, payload["source"], posted=True)
    result = env.receive(payload)
    assert result.state is IntakeState.POSTED and result.journal_id == journal.id
    assert env.row("f1").predecessor == "prior_journal"
    assert env.count(JournalEntry) == 1


def test_existing_journal_with_another_fingerprint_is_a_conflict(env: Env) -> None:
    payload = invoice("f1", "1")
    _prior_journal(env, payload["source"], posted=True, fingerprint="9" * 64)
    result = env.receive(payload)
    assert result.refusal_reason is RefusalReason.INTEGRITY_DIGEST_CONFLICT
    assert env.count(PostingIntakeConflict) == 1


# ---- output VAT timing (5.8) -------------------------------------------------------

_TRANSFER = {
    "TU": [["document_issued_on", "2026-12-01"], ["tax_code_id", "vat-std"]],
}


def _transfer(doc: str, seq: str) -> dict[str, Any]:
    logical = copy.deepcopy(logical_vectors()["post_invoice"])
    logical["source"].update(
        document_id=doc, fingerprint=(doc.encode().hex() * 64)[:64]
    )
    logical["sequence"] = ["2026-12-04T10:00:00.000000Z", "acct-0001", "1", seq, doc]
    logical["occurred_at"] = "2026-12-04T10:00:00.000000Z"
    logical["lines"] = [
        {
            "role": "output_tax_unsettled",
            "keys": _TRANSFER["TU"],
            "amount": 7500,
            "memo_code": None,
        },
        {
            "role": "output_tax_settled",
            "keys": _TRANSFER["TU"],
            "amount": -7500,
            "memo_code": None,
        },
    ]
    return seal_payload(logical)


def test_at_issue_suppresses_the_transfer(env: Env) -> None:
    result = env.receive(_transfer("t1", "1"))
    assert result.state is IntakeState.NO_POSTING
    assert env.row("t1").transfer_suppressed == 2
    assert env.count(JournalEntry) == 0


def test_on_settlement_posts_the_transfer_on_distinct_accounts(env: Env) -> None:
    env.enable(value=False)
    ids = env.chart.ids
    set_output_tax_timing_baseline(
        env.db,
        scope=env.scope,
        command=SetOutputTaxTimingBaseline(
            ((date(2000, 1, 1), "on_settlement"),),
            "cash basis",
            "user:finance",
            rules={
                "billing": env.rules(
                    {"output_tax_unsettled": {"tax_code_id": {"vat-std": ids["tu"]}}}
                )
            },
        ),
        catalogues=_registry(),
        tax_keys=TAX,
        idempotency_key=_key("base"),
        idempotency_expires_at=None,
    )
    env.enable()
    result = env.receive(_transfer("t2", "1"))
    assert result.state is IntakeState.POSTED
    assert env.row("t2").transfer_suppressed == 0
    lines = {
        (line.account_id, line.debit > 0): line.debit + line.credit
        for line in env.db.scalars(select(models.JournalLine))
    }
    assert lines == {(UUID(ids["tu"]), True): 75, (UUID(ids["ts"]), False): 75}


# ---- closed periods (5.7) ----------------------------------------------------------


def _close_dec(env: Env, *, lock: bool = False, windows: bool = True) -> None:
    from dotmac_accounting.service import lock_period

    period = env.db.scalar(
        select(models.FiscalPeriod).where(
            models.FiscalPeriod.start_date == date(2026, 12, 1)
        )
    )
    for offset in range(0, 32 if windows else 0):  # December + settle day
        day = date(2026, 12, 1) + timedelta(days=offset)
        _reconcile(env, WindowSummary(day, 0, "0" * 64))
    soft_close_period(
        env.db,
        scope=env.scope,
        period_id=period.id,
        evidence=PeriodCloseEvidence((CloseCheck("tb", True, "ref", "a" * 64),)),
        actor_ref="user:c",
        approval_reference="close",
        occurred_at=NOW,
    )
    if lock:
        lock_period(
            env.db,
            scope=env.scope,
            period_id=period.id,
            actor_ref="user:c",
            approval_reference="lock",
            occurred_at=NOW,
        )


def test_next_open_period_moves_a_soft_closed_date_forward(env: Env) -> None:
    _close_dec(env)
    open_period(
        env.db, scope=env.scope, period_id=env.chart.jan, actor_ref="u", occurred_at=NOW
    )
    result = env.receive(invoice("f1", "1", occurred="2026-12-20T10:00:00.000000Z"))
    row = env.row("f1")
    assert result.state is IntakeState.POSTED
    assert (row.posting_date, row.moved_reason) == (date(2027, 1, 1), "period_moved")
    journal = env.db.get(JournalEntry, row.journal_id)
    assert (
        journal.entry_date == date(2026, 12, 20) and "2026-12-20" in journal.description
    )


def test_locked_period_always_moves_and_no_open_period_waits_then_heals(
    env: Env,
) -> None:
    _close_dec(env, lock=True)
    held = env.receive(invoice("f1", "1", occurred="2026-12-20T10:00:00.000000Z"))
    assert held.waiting_reason is WaitingReason.PERIOD_NOT_OPEN
    open_period(
        env.db, scope=env.scope, period_id=env.chart.jan, actor_ref="u", occurred_at=NOW
    )
    env.clock[0] = NOW + timedelta(minutes=10)
    assert env.retry() == 1
    assert env.row("f1").moved_reason == "period_locked_moved"


def test_hold_policy_waits_on_a_soft_closed_period(env: Env) -> None:
    _close_dec(env)
    open_period(
        env.db, scope=env.scope, period_id=env.chart.jan, actor_ref="u", occurred_at=NOW
    )
    upsert_by_key(
        env.db,
        DOMAIN,
        CLOSED_PERIOD_POLICY.key,
        "hold",
        tenant_id=TENANT,
        changed_by=SettingChangeContext(actor_party_id=None, reason="hold"),
    )
    result = env.receive(invoice("f1", "1", occurred="2026-12-20T10:00:00.000000Z"))
    assert result.waiting_reason is WaitingReason.PERIOD_NOT_OPEN


def test_reopened_period_needs_its_token(env: Env) -> None:
    _close_dec(env)
    period = env.db.scalar(
        select(models.FiscalPeriod).where(
            models.FiscalPeriod.start_date == date(2026, 12, 1)
        )
    )
    reopen_period(
        env.db,
        scope=env.scope,
        period_id=period.id,
        actor_ref="u",
        approval_reference="re",
        reason="late fix",
        occurred_at=NOW,
    )
    upsert_by_key(
        env.db,
        DOMAIN,
        CLOSED_PERIOD_POLICY.key,
        "hold",
        tenant_id=TENANT,
        changed_by=SettingChangeContext(actor_party_id=None, reason="hold"),
    )
    held = env.receive(invoice("f1", "1", occurred="2026-12-20T10:00:00.000000Z"))
    assert held.waiting_reason is WaitingReason.PERIOD_NOT_OPEN

    def reopen(token: UUID):
        return post_in_reopened_period(
            env.db,
            env.scope,
            env.rt,
            command=PostInReopenedPeriod(
                owner="billing",
                document_kind="accounting_fact",
                document_id="f1",
                version="1",
                reopen_token=token,
                reason="late supplier invoice",
                actor="user:finance",
            ),
            idempotency_key=_key("reopen"),
            idempotency_expires_at=None,
        )

    wrong = reopen(UUID(int=1))
    assert wrong.state is IntakeState.WAITING
    token = env.db.get(models.FiscalPeriod, period.id).reopen_token
    right = reopen(token)
    assert right.state is IntakeState.POSTED
    journal = env.db.get(JournalEntry, right.journal_id)
    assert "reopen_by=user:finance" in journal.approval_reference
    # the command is governed: a disabled owner is refused
    env.enable(value=False)
    with pytest.raises(IntakeNotEnabled):
        reopen(token)
    assert env.row("f1").posting_date == date(2026, 12, 20)


# ---- opening items (R1b section 8, 10) ---------------------------------------------


@pytest.fixture
def carried(db, chart) -> Env:
    e = Env(db, chart, RecordingHealthSink())
    e.frozen("posting_timezone", "UTC")
    e.frozen("functional_currency", "NGN")
    e.frozen("opening_items", "carried")
    e.save_rules(e.rules({"opening_clearing": {"lane": {"*": chart.ids["payable"]}}}))
    with pytest.raises(PostingConfigRefused) as exc:  # no source, no seal
        e.enable()
    assert exc.value.code == "opening_seal_source_unbound"
    e.seal_sources["billing"] = FakeSeals()
    e.enable()
    return e


def _seal(
    carried: Env, *, rows: list[dict[str, Any]], held=(), count=None, digest=None
):
    count_, digest_ = chain_digest(
        (
            r["sequence"],
            r["source"]["document_id"],
            r["source"]["version"],
            r["source"]["fingerprint"],
        )
        for r in rows
    )
    return OpeningSealSummary(
        window_ref="window-0001",
        sealed_at=NOW,
        pre_seal_count=count_ if count is None else count,
        chained_digest=digest or digest_,
        held_partition_keys=tuple(held),
    )


def _opening(doc: str, seq: str, admission: str, partition: str = "acct-0001"):
    logical = copy.deepcopy(logical_vectors()["opening"])
    logical["source"].update(
        document_id=doc, fingerprint=(doc.encode().hex() * 64)[:64]
    )
    logical["sequence"] = ["2026-12-01T10:00:00.000000Z", partition, "1", seq, doc]
    logical["partition_key"] = partition
    logical["opening"] = {"window_ref": "window-0001", "admission": admission}
    return seal_payload(logical)


def test_carried_pre_seal_waits_until_the_seal_reconciles_then_no_posting(
    carried: Env,
) -> None:
    rows = [_opening("o1", "1", "pre_seal"), _opening("o2", "2", "pre_seal")]
    first = [carried.receive(r) for r in rows]
    assert all(r.waiting_reason is WaitingReason.OPENING_SEAL_PENDING for r in first)
    wrong = _seal(carried, rows=rows, digest="f" * 64)
    assert carried.rt and WindowState.MISMATCH == record_seal(carried, wrong)
    assert carried.row("o1").state == "waiting"
    assert ObservationCode.OPENING_SEAL_MISMATCH.value in codes(carried)
    # a different later statement for the same window is a conflict, not an update
    assert carried.count(PostingIntakeConflict) == 0
    good = _seal(carried, rows=rows)
    assert record_seal(carried, good) == WindowState.MISMATCH  # first statement stands
    assert carried.count(PostingIntakeConflict) == 1


def record_seal(env: Env, seal: OpeningSealSummary) -> WindowState:
    from dotmac_accounting.posting_engine import record_opening_seal

    return record_opening_seal(env.db, env.scope, env.rt, owner="billing", seal=seal)


def test_carried_seal_reconciles_and_releases_pre_seal_rows(carried: Env) -> None:
    rows = [_opening("o1", "1", "pre_seal"), _opening("o2", "2", "pre_seal")]
    carried.receive(rows[0])
    state = record_seal(carried, _seal(carried, rows=rows))  # one row in flight
    assert state == WindowState.OPEN  # arrival lag is not an alarm
    assert carried.health.observations == []
    carried.receive(rows[1])  # the late row reconciles the seal
    assert (
        carried.row("o1").state == "no_posting"
        and carried.row("o2").state == "no_posting"
    )
    assert carried.count(JournalEntry) == 0


def test_carried_post_seal_is_refused_and_held_release_follows_the_held_list(
    carried: Env,
) -> None:
    after = carried.receive(_opening("o9", "9", "post_seal"))
    assert after.refusal_reason is RefusalReason.OPENING_AFTER_SEAL
    held = _opening("h1", "3", "held_release", partition="acct-0007")
    stray = _opening("h2", "4", "held_release", partition="acct-0008")
    assert carried.receive(held).waiting_reason is WaitingReason.OPENING_SEAL_PENDING
    assert carried.receive(stray).waiting_reason is WaitingReason.OPENING_SEAL_PENDING
    record_seal(carried, _seal(carried, rows=[], held=["acct-0007"]))
    assert carried.row("h1").state == "no_posting"
    assert carried.row("h2").refusal_reason == "opening_after_seal"


def test_clearing_posts_opening_lines_whatever_the_admission(env: Env) -> None:
    env.save_rules(
        env.rules({"opening_clearing": {"lane": {"*": env.chart.ids["payable"]}}})
    )
    for i, admission in enumerate(("pre_seal", "post_seal", "held_release")):
        result = env.receive(_opening(f"c{i}", str(i), admission))
        assert result.state is IntakeState.POSTED
    assert env.count(JournalEntry) == 3


def test_held_partition_keys_must_be_sorted_and_unique() -> None:
    from dotmac_accounting.posting_runtime import SummaryInvalid, coerce_seal_summary

    for keys in (("b", "a"), ("a", "a")):
        with pytest.raises(SummaryInvalid):
            coerce_seal_summary(OpeningSealSummary("w", NOW, 0, "0" * 64, keys))
    coerce_seal_summary(OpeningSealSummary("w", NOW, 0, "0" * 64, ("a", "b")))


# ---- windows and the close guard ---------------------------------------------------


def _day_summary(env: Env, day: date, payloads: list[dict[str, Any]]) -> WindowSummary:
    count, digest = chain_digest(
        (
            p["sequence"],
            p["source"]["document_id"],
            p["source"]["version"],
            p["source"]["fingerprint"],
        )
        for p in payloads
    )
    return WindowSummary(day, count, digest)


def _reconcile(env: Env, summary: WindowSummary) -> WindowState:
    from dotmac_accounting.posting_engine import reconcile_window

    return reconcile_window(env.db, env.scope, env.rt, owner="billing", summary=summary)


def test_window_reopens_on_both_sides(env: Env) -> None:
    one = invoice("f1", "1")
    env.receive(one)
    day = date(2026, 12, 1)
    assert _reconcile(env, _day_summary(env, day, [one])) == WindowState.RECONCILED
    # intake side: a back-dated fact lands in the reconciled day
    two = invoice("f2", "2", occurred="2026-12-01T12:00:00.000000Z")
    env.receive(two)
    window = env.db.scalar(select(PostingIntakeWindow))
    assert window.state == "mismatch" and window.reconciled_at is not None
    assert ObservationCode.WINDOW_MISMATCH.value in codes(env)
    # the producer re-summarises and now agrees: it heals
    assert _reconcile(env, _day_summary(env, day, [one, two])) == WindowState.RECONCILED
    # producer side: the producer reports a fact the intake never received
    three = invoice("f3", "3", occurred="2026-12-01T13:00:00.000000Z")
    assert (
        _reconcile(env, _day_summary(env, day, [one, two, three]))
        == WindowState.MISMATCH
    )
    env.receive(three)
    assert env.db.scalar(select(PostingIntakeWindow)).state == "reconciled"


def test_a_window_that_is_not_settled_stays_open_not_mismatch(env: Env) -> None:
    env.clock[0] = datetime(2026, 12, 9, 0, 1, tzinfo=UTC)
    state = _reconcile(env, WindowSummary(date(2026, 12, 9), 1, "a" * 64))
    assert state == WindowState.OPEN


def test_close_guard_refuses_until_rows_are_terminal_and_windows_reconciled(
    env: Env,
) -> None:
    env.save_rules({"receivable": env.chart.ids["ar"]})
    stuck = invoice("f1", "1")
    env.receive(stuck)
    with pytest.raises(PostingIntakeIncomplete) as exc:
        _close_dec(env, windows=False)
    assert exc.value.code == "posting_intake_incomplete"
    env.save_rules(env.rules())
    env.clock[0] = NOW + timedelta(minutes=10)
    env.retry()
    with pytest.raises(PostingIntakeIncomplete):  # no window evidence yet
        _close_dec(env, windows=False)
    # reconcile every UTC day of December (empty days are (0, genesis))
    for offset in range(0, 31):
        day = date(2026, 12, 1) + timedelta(days=offset)
        payloads = [stuck] if offset == 0 else []
        _reconcile(env, _day_summary(env, day, payloads))
    env.clock[0] = NOW + timedelta(minutes=20)
    # the day after the period (settle window) is part of the guard too
    _reconcile(env, _day_summary(env, date(2027, 1, 1), []))
    _close_dec(env, windows=False)
    event = env.db.scalar(
        select(models.PeriodEvent).where(models.PeriodEvent.event_kind == "soft_close")
    )
    assert event.evidence["posting_intake"]["owners"] == ["billing"]


def test_close_guard_is_inert_for_a_tenant_that_never_used_the_intake(
    db, chart
) -> None:
    env_ = Env(db, chart, RecordingHealthSink())
    _close_dec(
        env_, windows=False
    )  # no owner, no rows, no windows: unchanged behaviour


def test_stale_reconciled_window_blocks_a_close(env: Env) -> None:
    env.receive(invoice("f1", "1"))
    _reconcile(env, _day_summary(env, date(2026, 12, 1), [invoice("f1", "1")]))
    env.clock[0] = NOW + timedelta(days=30)  # not re-checked within rescan_days
    from dotmac_accounting.posting_windows import assert_posting_intake_complete

    period = env.db.scalar(
        select(models.FiscalPeriod).where(
            models.FiscalPeriod.start_date == date(2026, 12, 1)
        )
    )
    with pytest.raises(PostingIntakeIncomplete):
        assert_posting_intake_complete(
            env.db, tenant_id=TENANT, period=period, now=env.clock[0]
        )


# ---- enable guard and frozen settings ----------------------------------------------


def test_enable_guard(db, chart) -> None:
    e = Env(db, chart, RecordingHealthSink())
    with pytest.raises(PostingConfigRefused) as exc:
        e.enable()
    assert exc.value.code in {"posting_timezone_unset", "functional_currency_unset"}
    e.frozen("posting_timezone", "UTC")
    with pytest.raises(PostingConfigRefused) as exc:
        e.enable()
    assert exc.value.code == "functional_currency_unset"
    e.frozen("functional_currency", "NGN")
    covered = UnprojectedFact(
        "accounting_fact", "old1", "1", "1" * 64, covered_by_seal=True
    )
    # a non-empty unprojected list alone never refuses
    assert e.enable([covered]) is True

    e.enable(value=False)
    loose = UnprojectedFact("accounting_fact", "old2", "1", "2" * 64)
    with pytest.raises(PostingConfigRefused) as exc:
        e.enable([covered, loose])
    assert exc.value.code == "source_before_projection_floor"
    # journaled under its identical identity by a predecessor writer: fine
    _prior_journal(
        e,
        {
            "owner": "billing",
            "document_kind": "accounting_fact",
            "document_id": "old2",
            "version": "1",
            "fingerprint": "2" * 64,
        },
        posted=True,
    )
    assert e.enable([covered, loose]) is True
    # journaled under another digest does not count
    bad = UnprojectedFact("accounting_fact", "old3", "1", "3" * 64)
    _prior_journal(
        e,
        {
            "owner": "billing",
            "document_kind": "accounting_fact",
            "document_id": "old3",
            "version": "1",
            "fingerprint": "4" * 64,
        },
        posted=True,
    )
    e.enable(value=False)
    with pytest.raises(PostingConfigRefused):
        e.enable([bad])


def test_frozen_settings_are_refused_once_an_intake_row_exists(env: Env) -> None:
    env.receive(vec("no_posting_lane_neutral"))
    with pytest.raises(
        PostingConfigRefused
    ) as exc:  # enabled: refused even with 0 rows
        env.frozen("opening_items", "carried")
    assert exc.value.code == "setting_frozen_owner_enabled"
    env.enable(value=False)
    with pytest.raises(PostingConfigRefused) as exc:
        env.frozen("opening_items", "carried")
    assert exc.value.code == "setting_frozen_intake_exists"
    with pytest.raises(PostingConfigRefused):
        env.frozen("settle_seconds", "5")


# ---- preview, status, protocol, jobs ------------------------------------------


def test_preview_writes_nothing_and_matches_the_posting(env: Env) -> None:
    payload = invoice("f1", "1")
    before = (
        env.count(PostingIntakeRow),
        env.count(JournalEntry),
        env.count(PostingIntakeWindow),
    )
    shown = preview(env.db, env.scope, env.rt, payload)
    assert before == (
        env.count(PostingIntakeRow),
        env.count(JournalEntry),
        env.count(PostingIntakeWindow),
    )
    assert shown.state is IntakeState.POSTED and shown.posting_date == date(2026, 12, 1)
    assert sum(line.debit for line in shown.lines) == sum(
        line.credit for line in shown.lines
    )
    assert env.health.observations == []
    env.receive(payload)
    ledger = {
        (line.account_id, line.debit, line.credit)
        for line in env.db.scalars(select(models.JournalLine))
    }
    assert {(p.account_id, p.debit, p.credit) for p in shown.lines} == ledger


def test_preview_reports_unmapped_and_negation(env: Env) -> None:
    env.save_rules({"receivable": env.chart.ids["ar"]})
    shown = preview(env.db, env.scope, env.rt, invoice("f1", "1"))
    assert shown.state is IntakeState.WAITING
    assert shown.waiting_reason is WaitingReason.ACCOUNT_UNMAPPED
    env.save_rules(env.rules())
    original = invoice("f2", "1")
    env.receive(original)
    shown = preview(env.db, env.scope, env.rt, reverse_of(original, "f3", "2"))
    assert shown.state is IntakeState.POSTED and len(shown.lines) == 3


def test_status_counts_and_protocol(env: Env) -> None:
    env.receive(invoice("f1", "1"))
    env.save_rules({"receivable": env.chart.ids["ar"]})
    env.receive(invoice("f2", "2", occurred="2026-12-02T10:00:00.000000Z"))
    status = intake_status(env.db, env.scope, owner="billing")
    assert dict(status.counts_by_state) == {"posted": 1, "waiting": 1}
    assert status.oldest_non_terminal_business_date == date(2026, 12, 2)
    engine = PostingEngine(env.rt)
    assert isinstance(engine, PostingIntake)
    assert engine.intake_status(env.db, env.scope, owner="billing").owner == "billing"


def test_stale_waiting_rows_are_observed(env: Env) -> None:
    env.save_rules({"receivable": env.chart.ids["ar"]})
    env.receive(invoice("f1", "1"))
    env.clock[0] = NOW + timedelta(hours=2)
    env.retry()
    assert ObservationCode.WAITING_STALE.value in codes(env)


def test_identity_keys_are_bounded_and_unique() -> None:
    class Src:
        owner, document_kind, version = "billing", "accounting_fact", "1"
        document_id = "x" * 255

    key = idempotency_key(Src, "create")
    assert len(key) <= 200 and key.endswith(":create")
    Src.document_id = "short"
    assert idempotency_key(Src, "post") == "post:billing:accounting_fact:short:1:post"
    assert len(journal_number("ERP-", Src, reversal=True)) <= 50


def test_job_specs_resolve_and_handlers_use_the_runner_outcome(env: Env) -> None:
    from dotmac_durable_timers.jobs import JobOutcome, JobRunContext

    assert {spec.code for spec in POSTING_JOBS} == {
        "posting_intake.retry",
        "posting_intake.rescan_windows",
    }
    assert all(
        spec.concurrency == "single" and spec.plane == "tenant" for spec in POSTING_JOBS
    )
    for spec in POSTING_JOBS:
        assert callable(resolve_job_handler(spec))
    context = JobRunContext(
        tenant_id=TENANT,
        module_code="accounting",
        job_code="posting_intake.retry",
        generation=1,
        timer_id=UUID(int=1),
        idempotency_key="k",
        attempt=1,
        scheduled_for=NOW,
        started_at=NOW,
    )
    unbind_posting_runtime()
    with pytest.raises(PostingRuntimeNotBound):
        retry_waiting_job(env.db, env.scope, context)
    bind_posting_runtime(env.rt)
    try:
        outcome = retry_waiting_job(env.db, env.scope, context)
        assert isinstance(outcome, JobOutcome) and outcome.counters == {"resolved": 0}
        assert isinstance(rescan_windows_job(env.db, env.scope, context), JobOutcome)
    finally:
        unbind_posting_runtime()


def test_rescan_pulls_missing_days_in_a_bounded_batch(env: Env) -> None:
    port = FakeSummaries()
    env.window_sources["billing"] = port
    env.clock[0] = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    assert rescan_windows(env.db, env.scope, env.rt) == 24  # rescan_batch
    assert port.calls == sorted(port.calls, reverse=True)  # newest missing first
    assert len(set(port.calls)) == 24
    # the next run continues with the days still missing (newest first)
    assert rescan_windows(env.db, env.scope, env.rt) == 21
    states = {w.state for w in env.db.scalars(select(PostingIntakeWindow))}
    assert states == {"reconciled"}
    # reconciled and freshly checked: nothing more to pull
    port.calls.clear()
    assert rescan_windows(env.db, env.scope, env.rt) == 0 and port.calls == []
    # an unavailable summary is retried on the next run, never recorded
    port.by_day = {}
    env.clock[0] = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    assert rescan_windows(env.db, env.scope, env.rt) == 0
    assert port.calls == [date(2026, 12, 3)]


def test_an_account_that_became_unusable_is_rechecked_at_posting_time(env: Env) -> None:
    account = env.db.get(models.Account, UUID(env.chart.ids["rev"]))
    account.is_active = False  # a direct change the rule save never saw
    env.db.flush()
    result = env.receive(invoice("f1", "1"))
    assert result.waiting_reason is WaitingReason.ACCOUNT_UNMAPPED
    assert env.row("f1").wait_detail["reason"] == "account_not_postable"
    account.is_active = True
    env.db.flush()
    env.clock[0] = NOW + timedelta(minutes=10)
    assert env.retry() == 1


def test_an_issue_date_before_the_first_timing_row_waits(env: Env) -> None:
    logical = copy.deepcopy(invoice("f1", "1"))
    logical.pop("digest")
    logical["lines"][2]["keys"] = [
        ["document_issued_on", "1999-01-01"],
        ["tax_code_id", "vat-std"],
    ]
    result = env.receive(seal_payload(logical))
    assert result.waiting_reason is WaitingReason.ACCOUNT_UNMAPPED
    assert env.row("f1").wait_detail["reason"] == "tax_timing_undefined_for_date"


def test_retry_pulls_the_seal_for_waiting_opening_rows(carried: Env) -> None:
    rows = [_opening("o1", "1", "pre_seal"), _opening("o2", "2", "pre_seal")]
    held = _opening("h1", "3", "held_release", partition="acct-0007")
    for payload in (*rows, held):
        carried.receive(payload)
    source = carried.seal_sources["billing"]
    carried.clock[0] = NOW + timedelta(minutes=10)
    carried.retry()  # unsealed at the producer: rows keep waiting, no queue
    assert source.calls == 1 and carried.row("o1").state == "waiting"
    source.by_ref["window-0001"] = _seal(carried, rows=rows, held=["acct-0007"])
    carried.clock[0] = NOW + timedelta(minutes=20)
    carried.retry()
    assert {carried.row(d).state for d in ("o1", "o2", "h1")} == {"no_posting"}
    calls = source.calls
    carried.retry()  # a reconciled seal is never pulled again
    assert source.calls == calls


def test_a_pulled_summary_that_does_not_reconcile_keeps_rows_waiting(
    carried: Env,
) -> None:
    rows = [_opening("o1", "1", "pre_seal")]
    carried.receive(rows[0])
    carried.seal_sources["billing"].by_ref["window-0001"] = _seal(
        carried, rows=rows, digest="f" * 64
    )
    carried.clock[0] = NOW + timedelta(minutes=10)
    carried.retry()
    assert carried.row("o1").state == "waiting"
    assert ObservationCode.OPENING_SEAL_MISMATCH.value in codes(carried)


def test_a_recorded_seal_lets_carried_be_enabled_without_a_source(db, chart) -> None:
    e = Env(db, chart, RecordingHealthSink())
    e.frozen("posting_timezone", "UTC")
    e.frozen("functional_currency", "NGN")
    e.frozen("opening_items", "carried")
    e.save_rules(e.rules({"opening_clearing": {"lane": {"*": chart.ids["payable"]}}}))
    db.add(
        models.PostingOpeningSeal(
            tenant_id=TENANT,
            owner="billing",
            window_ref="w",
            sealed_at=NOW,
            producer_count=0,
            producer_digest="0" * 64,
            held_partition_keys=[],
            state="reconciled",
            intake_count=0,
            intake_digest="0" * 64,
            reconciled_at=NOW,
        )
    )
    db.flush()
    assert e.enable() is True


class _Shape:
    """A producer's own frozen value, satisfying the Protocols by shape only."""

    def __init__(self, **kw: Any) -> None:
        self.__dict__.update(kw)


def test_values_read_through_a_port_are_validated_not_trusted(carried: Env) -> None:
    from dotmac_accounting.posting_runtime import (
        SummaryInvalid,
        coerce_seal_summary,
        coerce_window_summary,
    )

    good = _Shape(
        window_ref="w",
        sealed_at=NOW,
        pre_seal_count=1,
        chained_digest="a" * 64,
        held_partition_keys=("a", "b"),
    )
    assert coerce_seal_summary(good, expected_ref="w").held_partition_keys == ("a", "b")
    for change in (
        {"sealed_at": datetime(2026, 1, 1)},
        {"pre_seal_count": True},
        {"pre_seal_count": -1},
        {"chained_digest": "A" * 64},
        {"held_partition_keys": ("b", "a")},
        {"held_partition_keys": ("a", "a")},
        {"window_ref": "other"},
    ):
        with pytest.raises(SummaryInvalid):
            coerce_seal_summary(_Shape(**{**good.__dict__, **change}), expected_ref="w")
    with pytest.raises(SummaryInvalid):
        coerce_seal_summary(object())
    day = date(2026, 12, 1)
    ok = _Shape(window_date=day, count=0, chained_digest="0" * 64)
    assert coerce_window_summary(ok, expected_day=day).count == 0
    with pytest.raises(SummaryInvalid):
        coerce_window_summary(
            _Shape(window_date=day, count=1.5, chained_digest="0" * 64)
        )
    with pytest.raises(SummaryInvalid):
        coerce_window_summary(ok, expected_day=date(2026, 12, 2))
    # a bad pull leaves the rows waiting and raises an observation
    carried.receive(_opening("o1", "1", "pre_seal"))
    carried.seal_sources["billing"].by_ref["window-0001"] = _Shape(
        **{
            **good.__dict__,
            "window_ref": "window-0001",
            "held_partition_keys": ("b", "a"),
        }
    )
    carried.clock[0] = NOW + timedelta(minutes=10)
    carried.retry()
    assert carried.row("o1").state == "waiting"
    assert ObservationCode.SUMMARY_INVALID.value in codes(carried)
    # the push path validates too
    with pytest.raises(SummaryInvalid):
        record_seal(carried, _Shape(**{**good.__dict__, "chained_digest": "x"}))


def test_a_duplicate_sequence_in_an_intake_side_is_a_mismatch() -> None:
    from dotmac_accounting.posting_windows import (
        DUPLICATE_SEQUENCE_DIGEST,
        chain_digest,
    )

    a = (["s1"], "d1", "1", "a" * 64)
    b = (["s2"], "d2", "1", "b" * 64)
    count, digest = chain_digest([b, a])
    assert count == 2 and digest != DUPLICATE_SEQUENCE_DIGEST
    assert digest == chain_digest([a, b])[1]  # caller order never matters
    assert chain_digest([a, (["s1"], "d3", "1", "c" * 64)]) == (
        2,
        DUPLICATE_SEQUENCE_DIGEST,
    )


# ---- R2 fix-up -------------------------------------------------------------------


def _other_partition(doc: str, seq: str, partition: str) -> dict[str, Any]:
    logical = copy.deepcopy(invoice(doc, seq))
    logical.pop("digest")
    logical["partition_key"] = partition
    logical["sequence"][1] = partition
    return seal_payload(logical)


def test_f1_one_poisoned_row_does_not_stop_other_partitions(env: Env) -> None:
    env.save_rules({"receivable": env.chart.ids["ar"]})
    env.receive(invoice("bad", "1"))
    env.receive(_other_partition("good", "2", "acct-0009"))
    env.save_rules(env.rules())
    env.row("bad").payload = {"corrupt": True}  # a stored payload no parser accepts
    env.db.flush()
    env.clock[0] = NOW + timedelta(minutes=10)
    assert env.retry() == 1  # the pass survives and posts the other partition
    assert env.row("good").state == "posted" and env.row("bad").state == "waiting"
    assert env.row("bad").attempts >= 2 and env.row("bad").next_attempt_at is not None
    errors = [o for o in env.health.observations if o.code is ObservationCode.ROW_ERROR]
    assert errors and errors[0].detail["exception"] == "ContractViolation"
    assert "corrupt" not in str(errors[0].detail)


def test_f2_arrival_lag_is_open_not_critical_until_stale(env: Env) -> None:
    one = invoice("f1", "1")
    env.receive(one)
    two = invoice("f2", "2", occurred="2026-12-01T12:00:00.000000Z")
    day = date(2026, 12, 1)
    env.clock[0] = datetime(2026, 12, 2, 0, 10, tzinfo=UTC)  # settled, not stale
    assert _reconcile(env, _day_summary(env, day, [one, two])) == WindowState.OPEN
    assert env.health.observations == []  # the second row is still on its way
    env.clock[0] = datetime(2026, 12, 2, 4, 0, tzinfo=UTC)
    from dotmac_accounting.posting_windows import refresh_window

    window = env.db.scalar(select(PostingIntakeWindow))
    refresh_window(
        env.db,
        tenant_id=TENANT,
        owner="billing",
        window=window,
        producer=None,
        settle_seconds=300,
        now=env.clock[0],
        health=env.health,
    )
    assert ObservationCode.WINDOW_MISMATCH.value in codes(env)  # stale: now an alarm
    env.receive(two)
    assert env.db.scalar(select(PostingIntakeWindow)).state == "reconciled"


def test_f2_an_intake_ahead_of_its_producer_is_a_mismatch(env: Env) -> None:
    one = invoice("f1", "1")
    two = invoice("f2", "2", occurred="2026-12-01T12:00:00.000000Z")
    env.receive(one)
    env.receive(two)
    assert _reconcile(env, _day_summary(env, date(2026, 12, 1), [one])) == (
        WindowState.MISMATCH
    )
    assert env.health.observations[-1].detail["reason"] == "intake_ahead"


def test_f2_seal_counting_uses_the_opening_columns(carried: Env) -> None:
    carried.receive(_opening("o1", "1", "pre_seal"))
    carried.receive(invoice("f1", "2"))  # not an opening row
    row = carried.row("o1")
    assert (row.opening_window_ref, row.opening_admission) == (
        "window-0001",
        "pre_seal",
    )
    assert carried.row("f1").opening_window_ref is None
    from dotmac_accounting.posting_windows import seal_intake_count

    assert seal_intake_count(carried.db, TENANT, "billing", "window-0001") == 1


def test_f3_a_reversal_before_its_predecessor_waits_and_then_posts(env: Env) -> None:
    original = invoice("f1", "1")
    early = env.receive(reverse_of(original, "f2", "2"))  # arrives first
    assert early.waiting_reason is WaitingReason.PREDECESSOR_PENDING
    assert env.row("f2").wait_detail["why"] == "predecessor_not_received"
    env.receive(original)
    env.clock[0] = NOW + timedelta(minutes=10)
    env.retry()
    assert env.row("f2").state == "posted"
    assert env.row("f1").state == "posted"
    # the empty-line form (the producer says the predecessor is unprojected) refuses
    ghost = invoice("g1", "3")
    refused = env.receive(reverse_of(ghost, "g2", "4", lines=False))
    assert refused.refusal_reason is RefusalReason.PREDECESSOR_UNPOSTED


def test_f4_a_stored_zone_dates_the_rows_and_unset_is_refused_at_load(
    db, chart
) -> None:
    from dotmac_accounting.posting_runtime import effective_timezone

    e = Env(db, chart, RecordingHealthSink())
    with pytest.raises(PostingConfigRefused) as exc:  # no display fallback
        effective_timezone(db, TENANT)
    assert exc.value.code == "posting_timezone_unset"
    e.frozen("posting_timezone", "Africa/Lagos")
    e.frozen("functional_currency", "NGN")
    e.frozen("opening_items", "clearing")
    e.save_rules(e.rules())
    e.enable()
    late = invoice("f1", "1", occurred="2026-12-01T23:30:00.000000Z")
    e.receive(late)
    assert e.row("f1").business_date == date(2026, 12, 2)  # Lagos is UTC+1


def test_f4_the_display_zone_is_frozen_into_the_setting_at_enable(db, chart) -> None:
    from dotmac_accounting import posting_runtime
    from dotmac_accounting.posting_settings import POSTING_TIMEZONE
    from dotmac_kernel.settings_resolver import resolve

    e = Env(db, chart, RecordingHealthSink())
    e.frozen("functional_currency", "NGN")
    e.frozen("opening_items", "clearing")
    e.save_rules(e.rules())
    original = posting_runtime.resolve_display_timezone_name
    posting_runtime.resolve_display_timezone_name = lambda db_, tenant: "Asia/Tokyo"
    try:
        e.enable()
    finally:
        posting_runtime.resolve_display_timezone_name = original
    assert resolve(db, POSTING_TIMEZONE, scope=SettingScope.tenant(TENANT)) == (
        "Asia/Tokyo"
    )


def test_f6_a_disabled_owner_neither_starves_nor_bypasses_the_kill_switch(
    carried: Env,
) -> None:
    rows = [_opening("o1", "1", "pre_seal")]
    carried.receive(rows[0])
    carried.enable(value=False)
    carried.clock[0] = NOW + timedelta(minutes=10)
    assert carried.retry() == 0
    # a pushed seal cannot release a disabled owner's rows
    record_seal(carried, _seal(carried, rows=rows))
    assert carried.row("o1").state == "waiting"
    carried.enable()
    carried.clock[0] = NOW + timedelta(minutes=20)
    assert carried.retry() == 1 and carried.row("o1").state == "no_posting"


def test_f7_jobs_are_an_ok_noop_when_the_intake_is_not_adopted(db, chart) -> None:
    from dotmac_durable_timers.jobs import JobRunContext

    context = JobRunContext(
        tenant_id=TENANT,
        module_code="accounting",
        job_code="x",
        generation=1,
        timer_id=UUID(int=2),
        idempotency_key="k",
        attempt=1,
        scheduled_for=NOW,
        started_at=NOW,
    )
    unbind_posting_runtime()  # nothing bound, nothing enabled: still no dead letter
    for handler in (retry_waiting_job, rescan_windows_job):
        outcome = handler(db, chart.scope, context)
        assert outcome.detail == "intake_not_in_use"


def test_f9_a_foreign_draft_or_void_journal_is_a_conflict(env: Env) -> None:
    from dotmac_accounting.contracts import VoidDraftJournal
    from dotmac_accounting.service import void_draft_journal

    payload = invoice("d1", "1")
    draft = _prior_journal(env, payload["source"], posted=False)  # other lines
    result = env.receive(payload)
    assert result.refusal_reason is RefusalReason.INTEGRITY_DIGEST_CONFLICT
    assert env.count(PostingIntakeConflict) == 1
    assert env.db.get(JournalEntry, draft.id).status is JournalStatus.DRAFT
    other = invoice("d2", "2")
    voided = _prior_journal(env, other["source"], posted=False)
    void_draft_journal(
        env.db,
        scope=env.scope,
        command=VoidDraftJournal(voided.id, "mistake", "a", "b", "ref"),
        idempotency_key=_key("void"),
        idempotency_expires_at=None,
        voided_at=NOW,
    )
    assert env.receive(other).refusal_reason is (
        RefusalReason.INTEGRITY_DIGEST_CONFLICT
    )


def test_f9_a_draft_with_exactly_the_planned_lines_is_posted(env: Env) -> None:
    preview_ = preview(env.db, env.scope, env.rt, invoice("d3", "1"))
    payload = invoice("d3", "1")
    from dotmac_accounting.service import create_journal

    create_journal(
        env.db,
        scope=env.scope,
        command=CreateJournal(
            number="DRAFT-3",
            kind=JournalKind.STANDARD,
            entry_date=date(2026, 12, 1),
            posting_date=date(2026, 12, 1),
            currency_code="NGN",
            exchange_rate=Decimal(1),
            description="staged by another writer",
            source=SourceIdentity(
                "billing",
                "accounting_fact",
                "d3",
                "1",
                payload["source"]["fingerprint"],
            ),
            lines=tuple(
                JournalLineInput(p.account_id, debit=p.debit, credit=p.credit)
                for p in preview_.lines
            ),
        ),
        idempotency_key=_key("stage"),
        idempotency_expires_at=None,
        recorded_at=NOW,
    )
    assert env.receive(payload).state is IntakeState.POSTED
    assert env.count(JournalEntry) == 1


def test_f10_the_runtime_requires_a_health_sink() -> None:
    with pytest.raises(TypeError):
        PostingRuntime(catalogues=_registry())  # type: ignore[call-arg]


def test_q9_a_disabled_row_alone_does_not_put_an_owner_in_close_scope(env: Env) -> None:
    from dotmac_accounting.posting_windows import intake_owners

    assert intake_owners(env.db, TENANT) == ["billing"]  # enabled
    env.enable(value=False)
    assert intake_owners(env.db, TENANT) == []


def test_nit5_a_journal_conflict_records_fact_digests_on_both_sides(env: Env) -> None:
    payload = invoice("f1", "1")
    _prior_journal(env, payload["source"], posted=True, fingerprint="9" * 64)
    env.receive(payload)
    conflict = env.db.scalar(select(PostingIntakeConflict))
    assert conflict.subject_kind == "journal"
    assert conflict.existing_digest == "9" * 64
    assert conflict.received_digest == payload["source"]["fingerprint"]


# ---- R2b-1: every evaluation site is isolated -------------------------------------


def test_r2b1_a_bad_follower_does_not_fail_the_healthy_rows_receive(env: Env) -> None:
    env.save_rules({"receivable": env.chart.ids["ar"]})
    env.receive(invoice("b0", "1"))  # waits unmapped: holds its partition
    env.receive(invoice("f2", "3", occurred="2026-12-01T11:00:00.000000Z"))
    assert env.row("f2").waiting_reason == "predecessor_pending"
    env.row("f2").payload = {"corrupt": True}  # a follower no parser accepts
    env.db.flush()
    flat = logical_vectors()["no_posting_lane_neutral"]
    flat = copy.deepcopy(flat)
    flat["source"].update(document_id="n1")
    flat["sequence"] = ["2026-12-01T10:30:00.000000Z", "acct-0001", "1", "2", "n1"]
    result = env.receive(seal_payload(flat))  # terminal at once: releases followers
    assert result.state is IntakeState.NO_POSTING
    assert env.row("f2").state == "waiting" and env.row("f2").attempts >= 1
    assert ObservationCode.ROW_ERROR.value in codes(env)


def test_r2b1_a_bad_opening_row_does_not_roll_back_the_seal(carried: Env) -> None:
    rows = [_opening("o1", "1", "pre_seal"), _opening("o2", "2", "pre_seal")]
    for payload in rows:
        carried.receive(payload)
    seal = _seal(carried, rows=rows)
    carried.row("o2").payload = {"corrupt": True}
    carried.db.flush()
    assert record_seal(carried, seal) == WindowState.RECONCILED
    stored = carried.db.scalar(select(models.PostingOpeningSeal))
    assert stored.state == "reconciled"  # the seal survived the bad row
    assert carried.row("o1").state == "no_posting"
    assert carried.row("o2").state == "waiting"
    assert ObservationCode.ROW_ERROR.value in codes(carried)


def test_r2b1_a_bad_row_on_replay_returns_its_state(env: Env) -> None:
    env.save_rules({"receivable": env.chart.ids["ar"]})
    payload = invoice("f1", "1")
    env.receive(payload)
    env.row("f1").payload = {"corrupt": True}
    env.db.flush()
    again = env.receive(payload)  # same digest: replay, evaluation is isolated
    assert again.replay and again.state is IntakeState.WAITING


# ---- pre-a4 follow-up ----------------------------------------------------------


def test_e1_the_spec_default_display_zone_is_never_frozen_silently(db, chart) -> None:
    from dotmac_accounting.posting_settings import POSTING_TIMEZONE
    from dotmac_kernel.settings_models import DomainSetting
    from dotmac_kernel.settings_resolver import resolve

    e = Env(db, chart, RecordingHealthSink())
    e.frozen("functional_currency", "NGN")
    e.frozen("opening_items", "clearing")
    e.save_rules(e.rules())
    with pytest.raises(PostingConfigRefused) as exc:  # no explicit tenant row
        e.enable()
    assert exc.value.code == "posting_timezone_unset"
    db.add(
        DomainSetting(
            tenant_id=TENANT,
            scope_kind="tenant",
            domain="display",
            key="timezone",
            value_type="string",
            value_text="Asia/Tokyo",
        )
    )
    db.flush()
    e.enable()  # an explicit tenant choice is frozen once into the setting
    assert resolve(db, POSTING_TIMEZONE, scope=SettingScope.tenant(TENANT)) == (
        "Asia/Tokyo"
    )


def test_e1_a_deployment_seeds_the_zone_with_the_frozen_command(db, chart) -> None:
    e = Env(db, chart, RecordingHealthSink())
    e.frozen("posting_timezone", "Africa/Lagos")
    e.frozen("functional_currency", "NGN")
    e.frozen("opening_items", "clearing")
    e.save_rules(e.rules())
    assert e.enable() is True


def test_nit4_the_enable_guard_is_set_based_in_chunks(env: Env, monkeypatch) -> None:
    from dotmac_accounting import posting_enable

    env.enable(value=False)
    monkeypatch.setattr(posting_enable, "_GUARD_CHUNK", 2)
    facts = []
    for i in range(5):
        fingerprint = str(i) * 64
        _prior_journal(
            env,
            {
                "owner": "billing",
                "document_kind": "accounting_fact",
                "document_id": f"old{i}",
                "version": "1",
                "fingerprint": fingerprint,
            },
            posted=True,
        )
        facts.append(UnprojectedFact("accounting_fact", f"old{i}", "1", fingerprint))
    assert env.enable(facts) is True  # all journaled, three chunks
    env.enable(value=False)
    facts.append(UnprojectedFact("accounting_fact", "missing", "1", "f" * 64))
    with pytest.raises(PostingConfigRefused) as exc:
        env.enable(facts)
    assert exc.value.code == "source_before_projection_floor"
    assert "facts=1" in exc.value.detail


def test_tenant_lock_checks_the_tenant_and_is_a_noop_off_postgres(env: Env) -> None:
    from dotmac_accounting.contracts import NotFound
    from dotmac_accounting.service import _tenant_lock

    _tenant_lock(env.db, TENANT)  # exclusive: no-op on SQLite
    _tenant_lock(env.db, TENANT, shared=True)  # shared: likewise
    with pytest.raises(NotFound):
        _tenant_lock(env.db, UUID(int=12345))
