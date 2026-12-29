"""The gate after a restore (D-1795): a charge of something begun before the
pause waits for a person. Written new, not run.

Stand-ins: no database; the restore, the answer and the connections are given by
each case.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_billing import DocumentsRefused, money_back, service
from dotmac_billing.papers import _replaces
from dotmac_kernel.app_keys import LastRestore
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import ConflictError
from dotmac_money_flows import (
    charging,
    charging_switch,
    provider_money,  # answers for lists
    waiting,
)
from dotmac_subscriptions.charged import charges

TENANT = uuid.uuid4()
BACKUP = datetime(2026, 3, 10, 8, tzinfo=UTC)
PAUSE = datetime(2026, 3, 12, 8, tzinfo=UTC)
RESTORE = LastRestore("second", BACKUP, PAUSE, PAUSE + timedelta(hours=1))


def _charge(starts: datetime | None, due: datetime = PAUSE + timedelta(days=2)) -> Any:
    return SimpleNamespace(
        key=object(),
        billing_account_id=uuid.uuid4(),
        starts_at=starts,
        used_in=None,
        due_at=due,
    )


def _gate(monkeypatch, restore, *, answered: str = "", declared=None) -> Any:
    monkeypatch.setattr(charging, "last_restore", lambda db: restore)
    monkeypatch.setattr(
        charging, "began_at", lambda d, t, c: declared or c.starts_at or c.due_at
    )
    monkeypatch.setattr(charging, "company_day", lambda d, t, at: at.date())
    monkeypatch.setattr(waiting, "answered", lambda d, t, key, mark: mark == answered)
    return lambda charge: charging._held_after_restore(None, TENANT, charge)


def test_never_restored_holds_nothing(monkeypatch) -> None:
    _gate(monkeypatch, None)(_charge(BACKUP - timedelta(days=9)))


@pytest.mark.parametrize(
    ("starts", "held"),
    [
        # also long before the backup: it may have waited there and been billed
        (BACKUP - timedelta(days=30), True),
        (BACKUP + timedelta(hours=1), True),
        (PAUSE, False),
        (PAUSE + timedelta(days=20), False),
    ],
)
def test_what_began_before_the_pause_waits(monkeypatch, starts, held) -> None:
    gate = _gate(monkeypatch, RESTORE)
    if not held:
        gate(_charge(starts))
        return
    with pytest.raises(DocumentsRefused) as said:
        gate(_charge(starts))
    assert (said.value.code, said.value.restore) == ("after_restore", "second")


def test_a_one_time_price_is_judged_by_the_services_first_day(monkeypatch) -> None:
    gate = _gate(monkeypatch, RESTORE, declared=BACKUP - timedelta(days=200))
    with pytest.raises(DocumentsRefused):
        gate(_charge(PAUSE + timedelta(days=3)))


def test_data_bought_after_the_restore_is_not_asked(monkeypatch) -> None:
    # its month began before the pause; the order didn't
    gate = _gate(monkeypatch, RESTORE, declared=PAUSE + timedelta(days=1))
    gate(_charge(datetime(2026, 3, 1, tzinfo=UTC)))


@pytest.mark.parametrize(("answered", "held"), [("second", False), ("first", True)])
def test_an_answer_counts_for_its_own_restore_only(
    monkeypatch, answered: str, held: bool
) -> None:
    gate = _gate(monkeypatch, RESTORE, answered=answered)
    charge = _charge(BACKUP)
    # asked twice: the same answer
    for _ in range(2):
        if held:
            with pytest.raises(DocumentsRefused):
                gate(charge)
        else:
            gate(charge)


def test_bill_it_is_shut_and_nothing_a_person_sets_opens_it() -> None:
    assert waiting.BILL_AGAIN_READY is False
    record = SimpleNamespace(answered_restore=None)
    with pytest.raises(ConflictError, match="isn't open yet"):
        waiting._bill_it(None, record, None, PAUSE)
    assert record.answered_restore is None


@pytest.mark.parametrize(
    ("unread", "asked", "refused"),
    [(True, "second", "read to the end"), (False, "first", "press Try again")],
)
def test_opened_it_still_wants_the_list_and_this_restore(
    monkeypatch, unread: bool, asked: str, refused: str
) -> None:
    provider = uuid.uuid4()
    monkeypatch.setattr(waiting, "BILL_AGAIN_READY", True)
    monkeypatch.setattr(waiting, "object_session", lambda record: object())
    monkeypatch.setattr(waiting, "_may_issue", lambda *a: True)
    monkeypatch.setattr(waiting, "last_restore", lambda db: RESTORE)
    monkeypatch.setattr(provider_money, "connections_of", lambda *a: {provider})
    monkeypatch.setattr(
        provider_money,
        "read_connections",
        lambda *a, **k: set() if unread else {provider},
    )
    record = SimpleNamespace(
        tenant_id=TENANT, asked_restore=asked, answered_restore=None
    )
    with pytest.raises(ConflictError, match=refused):
        waiting._bill_it(None, record, None, PAUSE)
    assert record.answered_restore is None


@pytest.mark.parametrize(
    ("began", "says"),
    [
        (BACKUP - timedelta(days=9), True),
        (PAUSE + timedelta(days=1), False),
    ],
)
def test_an_invoice_for_what_began_before_the_pause_says_so(
    monkeypatch, began: datetime, says: bool
) -> None:
    obligation = SimpleNamespace(period_start=PAUSE + timedelta(days=5))
    monkeypatch.setattr(service, "last_restore", lambda db: RESTORE)
    monkeypatch.setattr(service, "_one", lambda *a, **k: obligation)
    monkeypatch.setattr(money_back, "began", lambda *a: began)
    document = SimpleNamespace(
        obligation_id=uuid.uuid4(), replaces_from=None, replaces_until=None
    )
    service._say_what_it_replaces(
        None,
        scope=TenantScope(TENANT),
        plane=SimpleNamespace(obligation=object()),
        document=document,
    )
    assert (document.replaces_until == PAUSE) is says


@pytest.mark.parametrize(
    ("since", "words"),
    [(BACKUP, "sent between 10 March 2026 and 12 March 2026"), (None, "sent before")],
)
def test_the_sentence_on_the_invoice(monkeypatch, since, words: str) -> None:
    monkeypatch.setattr("dotmac_billing.papers.company_day", lambda d, t, at: at.date())
    ctx = SimpleNamespace(db=None, tenant_id=TENANT)
    document = SimpleNamespace(replaces_from=since, replaces_until=PAUSE)
    assert words in _replaces(ctx, document)
    plain = SimpleNamespace(replaces_from=None, replaces_until=None)
    assert _replaces(ctx, plain) == ""


def test_began_and_begun_are_two_questions(monkeypatch) -> None:
    """The switch's "begun" says nothing about when a thing began (G2)."""
    monkeypatch.setattr(charging, "declared_begun", lambda *a: PAUSE)
    monkeypatch.setattr(
        charging, "_source", lambda key: SimpleNamespace(really_began=None)
    )
    starts = BACKUP - timedelta(days=60)
    charge = _charge(starts)
    assert charging.began_at(None, TENANT, charge) == starts
    monkeypatch.setattr(charging_switch, "company_day", lambda d, t, at: at.date())
    assert charging_switch.begun_on(None, TENANT, charge) == PAUSE.date()


@pytest.mark.parametrize(
    ("changed", "held"),
    [(PAUSE + timedelta(days=1), False), (BACKUP, True)],
)
def test_a_plan_difference_is_judged_by_the_change(
    monkeypatch, changed: datetime, held: bool
) -> None:
    change = SimpleNamespace(tenant_id=TENANT, changed_at=changed)
    db = SimpleNamespace(get=lambda *a: change)
    key = SimpleNamespace(
        source_system=charges.SOURCE_SYSTEM,
        source_fact_version="0.1",
        source_fact_id=str(uuid.uuid4()),
    )
    assert (charges.really_began(db, TENANT, key) < PAUSE) is held


@pytest.mark.parametrize(
    ("state", "stopped", "index", "goes_on"),
    [
        ("needs_a_look", True, 3, True),  # March stopped: April is asked
        ("waiting", False, 3, False),  # March only waits: nothing, as before
        ("needs_a_look", False, 3, False),
        ("needs_a_look", True, None, False),  # prepaid isn't let go
    ],
)
def test_a_stopped_period_does_not_hold_back_the_next(
    monkeypatch, state: str, stopped: bool, index: int | None, goes_on: bool
) -> None:
    monkeypatch.setattr(charges, "charge_stopped", lambda *a: stopped)
    monkeypatch.setattr(charges, "_row_key", lambda row: "march")
    row = SimpleNamespace(period_index=index)
    answer = SimpleNamespace(state=state)
    assert charges._let_go(None, uuid.uuid4(), row, answer) is goes_on


def test_a_final_bill_asks_past_a_stopped_period(monkeypatch) -> None:
    version = SimpleNamespace(id=uuid.uuid4())
    march = SimpleNamespace(period_index=3, number=1)
    looked: list[list] = []
    monkeypatch.setattr(charges, "company_midnight", lambda *a: PAUSE)
    monkeypatch.setattr(charges, "_versions", lambda *a: [version])
    monkeypatch.setattr(charges, "_line", lambda *a: object())
    monkeypatch.setattr(charges, "_asked", lambda *a: [march])
    monkeypatch.setattr(
        charges, "line_state", lambda *a: SimpleNamespace(state="needs_a_look")
    )
    monkeypatch.setattr(charges, "_credited_newest", lambda *a: False)
    monkeypatch.setattr(charges, "carried_now", lambda *a: False)
    monkeypatch.setattr(charges, "_row_key", lambda row: "march")
    monkeypatch.setattr(
        charges, "_next_postpaid", lambda v, history, *a, **k: looked.append(history)
    )
    db = SimpleNamespace(scalars=lambda query: [uuid.uuid4()])
    contract = SimpleNamespace(id=uuid.uuid4(), ended_on=PAUSE, counts_from=None)
    report = SimpleNamespace(waiting=[], unanswered=[], unpriced=[])
    for stopped in (True, False):
        monkeypatch.setattr(charges, "charge_stopped", lambda *a, s=stopped: s)
        charges._final_periods(
            db, uuid.uuid4(), contract, PAUSE, PAUSE, None, False, report
        )
    assert looked == [[march]]  # asked for what follows March only when stopped


@pytest.mark.parametrize("ends", [True, False])
def test_stop_is_refused_where_it_would_end_billing(monkeypatch, ends: bool) -> None:
    monkeypatch.setattr(charging, "stop_would_end_billing", lambda *a: ends)
    if ends:
        with pytest.raises(ConflictError, match="end the service first"):
            waiting._keep_it_asked(None, uuid.uuid4(), "key")
    else:
        waiting._keep_it_asked(None, uuid.uuid4(), "key")


@pytest.mark.parametrize("may_read", [True, False])
def test_the_preview_asks_the_right_to_read_accounts(monkeypatch, may_read) -> None:
    tenant = uuid.uuid4()
    row = SimpleNamespace(tenant_id=tenant, billing_account_id=uuid.uuid4())
    asked: list[str] = []
    monkeypatch.setattr(waiting, "last_restore", lambda db: object())
    monkeypatch.setattr(waiting, "_may_issue", lambda *a: True)
    monkeypatch.setattr(charging, "unused_money", lambda *a: asked.append("money"))
    ctx = SimpleNamespace(
        db=SimpleNamespace(get=lambda *a: row),
        tenant_id=tenant,
        can=lambda right: may_read,
    )
    if may_read:  # it goes on to the figures
        with pytest.raises(AttributeError):
            waiting.bill_it_shows(ctx, str(uuid.uuid4()))
        assert asked == ["money"]
    else:
        assert waiting.bill_it_shows(ctx, str(uuid.uuid4())).rows == ()
        assert asked == []


def test_shut_bill_it_is_not_offered(monkeypatch) -> None:
    steps: dict = {}
    monkeypatch.setattr(waiting, "actions_of", lambda *a, **k: steps.update(k["steps"]))
    monkeypatch.setattr(waiting, "last_restore", lambda db: object())
    waiting.wire(object())
    ctx = SimpleNamespace(db=None)
    assert not steps["bill_it"].offered(ctx)
    monkeypatch.setattr(waiting, "BILL_AGAIN_READY", True)
    assert steps["bill_it"].offered(ctx)


def test_two_periods_stopped_in_a_row_hold_back_nothing(monkeypatch) -> None:
    monkeypatch.setattr(charges, "charge_stopped", lambda *a: True)
    monkeypatch.setattr(charges, "_row_key", lambda row: row.number)
    for number in (1, 2):  # April, then May
        row = SimpleNamespace(period_index=number + 3, number=number)
        answer = SimpleNamespace(state="needs_a_look")
        assert charges._let_go(None, uuid.uuid4(), row, answer)


def test_a_stopped_last_period_holds_up_no_statement(monkeypatch) -> None:
    version = SimpleNamespace(id=uuid.uuid4())
    monkeypatch.setattr(charges, "company_midnight", lambda *a: PAUSE)
    monkeypatch.setattr(charges, "_versions", lambda *a: [version])
    monkeypatch.setattr(charges, "_line", lambda *a: object())
    monkeypatch.setattr(
        charges, "_asked", lambda *a: [SimpleNamespace(period_index=3, number=1)]
    )
    monkeypatch.setattr(
        charges, "line_state", lambda *a: SimpleNamespace(state="needs_a_look")
    )
    monkeypatch.setattr(charges, "charge_stopped", lambda *a: True)
    monkeypatch.setattr(charges, "_row_key", lambda row: "march")
    monkeypatch.setattr(charges, "_credited_newest", lambda *a: False)
    monkeypatch.setattr(charges, "carried_now", lambda *a: False)
    monkeypatch.setattr(charges, "_next_postpaid", lambda *a, **k: None)
    db = SimpleNamespace(scalars=lambda query: [uuid.uuid4()])
    contract = SimpleNamespace(id=uuid.uuid4(), ended_on=PAUSE, counts_from=None)
    report = SimpleNamespace(waiting=[], unanswered=[], unpriced=[])
    found = charges._final_periods(
        db, uuid.uuid4(), contract, PAUSE, PAUSE, None, False, report
    )
    assert found == [] and report.waiting == []
