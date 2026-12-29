"""A record from a file starts nothing by itself (D-1669). Not run."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_banking.statement_import import STATEMENT_KIND as BANK_KIND
from dotmac_billing.payment_import import PAYMENT_KIND
from dotmac_durable_timers import tasks
from dotmac_expenses.statement_import import STATEMENT_KIND as CARD_KIND
from dotmac_imports import pages
from dotmac_imports.records import write_record
from dotmac_integration import record_telling
from dotmac_kernel import automation_port
from dotmac_kernel.automation_port import ScheduledRule
from dotmac_kernel.file_origin import from_a_file, loading_a_file
from dotmac_kernel.messaging import worker
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payables.supplier_import import SUPPLIER_KIND
from dotmac_workflow_runtime import automation_events
from jinja2 import Environment


def test_the_writer_of_a_load_is_marked_and_nothing_after_it() -> None:
    seen = []
    kind = SimpleNamespace(
        daily=False, write=lambda context, record: seen.append(from_a_file()) or {}
    )
    context = SimpleNamespace(
        db=SimpleNamespace(flush=lambda: seen.append(from_a_file()))
    )

    write_record(kind, context, None)

    assert seen == [True, True]
    assert from_a_file() is False


def test_a_mark_passed_on_is_never_taken_off() -> None:
    with loading_a_file(), loading_a_file(False):
        assert from_a_file()
    with loading_a_file(False):
        assert not from_a_file()


def test_an_outbox_row_keeps_whether_a_load_queued_it() -> None:
    default = OutboxEvent.__table__.c.from_a_file.default

    assert default.arg(None) is False
    with loading_a_file():
        assert default.arg(None) is True


def test_the_relay_gives_the_mark_back_to_what_delivers(monkeypatch) -> None:
    seen = []
    tenant_db = SimpleNamespace(
        execute=lambda *a, **k: None,
        scalar=lambda query: True,
        commit=lambda: None,
        rollback=lambda: None,
        close=lambda: None,
    )
    monkeypatch.setattr(
        worker, "record_success", stand_in(worker.record_success, lambda *a, **k: None)
    )
    event = SimpleNamespace(
        id=uuid4(), tenant_id=uuid4(), event_type="a.b.v1", payload={}, attempts=1
    )

    worker._deliver_one(
        dispatcher_db=SimpleNamespace(commit=lambda: None),
        tenant_session_factory=lambda: tenant_db,
        transport=SimpleNamespace(deliver=lambda e, db: seen.append(from_a_file())),
        event=event,
        worker_id="w",
        policy=worker.RelayPolicy(),
    )

    assert seen == [True]
    assert from_a_file() is False


def test_no_rule_run_is_noted_for_a_loaded_record(monkeypatch) -> None:
    heard = []
    monkeypatch.setattr(automation_events, "_happened", lambda session: ["one"])
    monkeypatch.setattr(automation_events, "_tell", lambda c, h: heard.append(h))
    # no ``info``: going on to the rules would fail here
    session = SimpleNamespace(connection=lambda: None)

    with loading_a_file():
        automation_events._note(session)

    assert heard == [["one"]]


class _Connection:
    def __init__(self, subscriptions: list) -> None:
        self.subscriptions = subscriptions
        self.written: list = []

    def execute(self, statement):
        if statement.is_insert:
            self.written.append(statement.compile().params)
            return None
        return SimpleNamespace(
            all=lambda: self.subscriptions,
            scalar=lambda: datetime(2026, 12, 27, tzinfo=UTC),
        )


def _heard(on_event: str) -> list:
    subscription = SimpleNamespace(
        id=uuid4(),
        on_event=on_event,
        to_state="",
        stopped_at=None,
        address_changed_at=None,
    )
    connection = _Connection([subscription])
    kind = SimpleNamespace(code="customer")
    record_telling.Hearing().happened(
        connection, [(kind, uuid4(), uuid4(), {"made"}, None)]
    )
    return connection.written


def test_a_loaded_record_is_not_told_on_its_event() -> None:
    assert len(_heard("made")) == 1
    with loading_a_file():
        assert _heard("made") == []


def test_a_schedule_passes_over_what_a_load_saved(monkeypatch) -> None:
    table = record_telling.TenantRecordSubscription.__table__  # has updated_at
    monkeypatch.setattr(record_telling, "can_be_scheduled", lambda code: True)
    monkeypatch.setattr(record_telling, "kind_named", lambda code: (None, table))
    monkeypatch.setattr(record_telling.sa, "select", lambda *a: _Query())

    with loading_a_file():
        written = _heard("schedule")

    assert [row["status"] for row in written] == ["dropped"]


class _Query:
    is_insert = False

    def where(self, *conditions):
        return self


def test_a_load_is_asked_about_scheduled_rules_of_what_it_makes(monkeypatch) -> None:
    rules = [
        ScheduledRule(uuid4(), "A", "subscription", True),
        ScheduledRule(uuid4(), "B", "lead", False),
    ]
    monkeypatch.setattr(automation_port, "_SCHEDULED", [lambda db, tenant: rules])

    named = automation_port.scheduled_rules(None, uuid4(), ("lead",))
    assert [r.name for r in named] == ["B"]
    # a kind that does not say what it makes: all of them
    assert len(automation_port.scheduled_rules(None, uuid4(), ())) == 2


def test_import_waits_for_the_tick_on_the_rules_named(monkeypatch) -> None:
    rules = (ScheduledRule(uuid4(), "A", "lead", True),)
    at = SimpleNamespace(db=None, tenant_id=uuid4(), caller=None)
    monkeypatch.setattr(pages, "get_run", lambda *a, **k: SimpleNamespace(kind="k"))
    monkeypatch.setattr(pages, "clocked_rules", lambda *a: rules)

    for seen in ("", str(uuid4())):
        with pytest.raises(pages.Refused):
            pages.import_checked(at, uuid4(), seen)


def test_a_load_never_shares_a_queued_run_with_other_work() -> None:
    assert tasks._of_a_load("x:1") != "x:1"
    assert len(tasks._of_a_load("k" * 200)) <= 200


def test_what_follows_daily_work_by_file_is_unmarked() -> None:
    """A loaded payment: the balance run it queues is as if typed."""
    seen = []
    kind = SimpleNamespace(
        daily=True, write=lambda context, record: seen.append(from_a_file()) or {}
    )

    write_record(kind, SimpleNamespace(db=SimpleNamespace(flush=lambda: None)), None)

    assert seen == [False]
    assert PAYMENT_KIND.daily and BANK_KIND.daily and CARD_KIND.daily
    assert not SUPPLIER_KIND.daily


def test_a_task_planned_for_later_by_a_load_is_unmarked(monkeypatch) -> None:
    seen = []
    real = tasks.enqueue_task

    def later(db, **given):
        seen.append(from_a_file())

    monkeypatch.setattr(tasks, "enqueue_task", later)
    with loading_a_file():
        real(
            SimpleNamespace(flush=lambda: seen.append(from_a_file())),
            tenant_id=uuid4(),
            task="a:b",
            args={},
            run_at=datetime(2999, 1, 1, tzinfo=UTC),
        )
        assert from_a_file()

    # saved what was pending as the load's, then planned unmarked
    assert seen == [True, False]


_AUTOMATIONS = "zz.automations.read"


def _two_rules() -> tuple[ScheduledRule, ...]:
    return (
        ScheduledRule(uuid4(), "Chase leads", "zz_lead", False, _AUTOMATIONS),
        ScheduledRule(
            uuid4(), "Tell payroll who leaves", "zz_pay", False, _AUTOMATIONS
        ),
    )


def _holds(monkeypatch, *rights: str) -> None:
    monkeypatch.setattr(
        pages, "held_rights", lambda db, caller, codes: frozenset(rights) & set(codes)
    )
    monkeypatch.setattr(
        pages,
        "kind_named",
        lambda code: (SimpleNamespace(read=f"{code}.read"), None),
    )


def _unseen_line(unseen: int) -> str:
    """The page's line about the rules that are only counted."""
    text = (
        Path(pages.__file__).parent / "templates/admin/imports/_run.html"
    ).read_text()
    line = next(
        one for one in text.splitlines() if one.startswith("{% if rules_unseen")
    )
    return Environment(autoescape=True).from_string(line).render(rules_unseen=unseen)


def test_a_rule_on_records_you_do_not_see_is_counted_never_named(monkeypatch) -> None:
    rules = _two_rules()
    at = SimpleNamespace(db=None, tenant_id=uuid4(), caller=None)
    _holds(monkeypatch, "zz_lead.read")

    named = pages.readable_rules(at, rules)

    assert [rule.name for rule in named] == ["Chase leads"]
    said = _unseen_line(len(rules) - len(named))
    assert "1 on records you don" in said
    assert "payroll" not in said

    # who reads automations reads every name
    _holds(monkeypatch, _AUTOMATIONS)
    assert pages.readable_rules(at, rules) == rules


def test_the_tick_stands_for_the_rules_that_are_only_counted(monkeypatch) -> None:
    rules = _two_rules()
    at = SimpleNamespace(db=None, tenant_id=uuid4(), caller=None)
    _holds(monkeypatch, "zz_lead.read")
    monkeypatch.setattr(pages, "get_run", lambda *a, **k: SimpleNamespace(kind="k"))
    monkeypatch.setattr(pages, "clocked_rules", lambda *a: rules)

    # a key of the named ones alone is not what the page's tick carries
    with pytest.raises(pages.Refused):
        pages.import_checked(at, uuid4(), pages.rules_key(rules[:1]))
    assert pages.rules_key(rules) != pages.rules_key(rules[:1])
