"""D-1147: one time-ordered account of a customer, each line only for who may
read its record. Sources and lists are stood in; the rule under test is the
putting together."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_billing import customers_link, money_back
from dotmac_customers import timeline
from dotmac_kernel.lists import ListContext
from dotmac_kernel.records import Entry
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_services import customer_events as service_events
from dotmac_services.contracts import ServiceStatus

TENANT, ACCOUNT, PARTY = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
START = datetime(2026, 1, 1, tzinfo=UTC)


def _at(day: int) -> datetime:
    return START + timedelta(days=day)


class _Db:
    def begin_nested(self) -> object:
        return nullcontext()

    def get(self, _model: object, key: uuid.UUID) -> object:
        if key != ACCOUNT:
            return None
        return SimpleNamespace(id=ACCOUNT, tenant_id=TENANT, party_id=PARTY)


def _ctx(*rights: str) -> ListContext:
    return ListContext(
        db=_Db(),  # type: ignore[arg-type]
        tenant_id=TENANT,
        actor=None,
        actor_id=str(uuid.uuid4()),
        now=_at(100),
        permissions=frozenset(rights),
        audience="staff",
    )


def _source(code: str, days: Sequence[int]) -> timeline.Source:
    newest = sorted(days, reverse=True)

    def moments(
        _db: object, _account: object, limit: int, offset: int
    ) -> list[timeline.Moment]:
        return [
            timeline.Moment(f"{code}-{day}", _at(day), f"{code} {day}")
            for day in newest[offset : offset + limit]
        ]

    return timeline.Source(code, code, code.title(), moments)


class _List:
    """A record's own list: it answers only the ids this person may see."""

    def __init__(self, right: str, hidden: frozenset[str] = frozenset()) -> None:
        self.right, self.hidden = right, hidden

    def records(self, ctx: ListContext, ids: Sequence[str]) -> dict[str, object]:
        assert ctx.can(self.right)
        return {one: {} for one in ids if one not in self.hidden}


@pytest.fixture
def lists(monkeypatch: pytest.MonkeyPatch) -> dict[str, tuple[str, _List]]:
    found = {
        "invoice": ("money.read", _List("money.read")),
        "ticket": ("tickets.read", _List("tickets.read", frozenset({"ticket-9"}))),
    }
    monkeypatch.setattr(
        timeline,
        "_sources",
        lambda: (_source("invoice", (1, 4, 7)), _source("ticket", (2, 5, 9))),
    )
    monkeypatch.setattr(timeline, "_kinds", lambda: found)
    return found


def _own(many: int) -> list[Entry]:
    return [Entry("c1", _at(6), "staff", "changed")][:many]


def _page(ctx: ListContext, limit: int = 10, offset: int = 0) -> list[str]:
    return [
        e.id for e in timeline.lines(ctx, ACCOUNT, _own, limit=limit, offset=offset)
    ]


def test_newest_first_across_the_modules_and_page_by_page(lists: object) -> None:
    ctx = _ctx("money.read", "tickets.read")
    whole = [
        "invoice:invoice-7",
        "change:c1",
        "ticket:ticket-5",
        "invoice:invoice-4",
        "ticket:ticket-2",
        "invoice:invoice-1",
    ]
    assert _page(ctx) == whole
    assert _page(ctx, 2, 0) + _page(ctx, 2, 2) + _page(ctx, 2, 4) == whole


def test_a_record_somebody_may_not_see_is_not_there(lists: object) -> None:
    assert _page(_ctx("tickets.read")) == [
        "change:c1",
        "ticket:ticket-5",
        "ticket:ticket-2",
    ]


def test_a_source_that_fails_says_so_and_the_others_stay(
    lists: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(*_: object) -> list[timeline.Moment]:
        raise RuntimeError("made up")

    broken = timeline.Source("ticket", "ticket", "Ticket", fails)
    monkeypatch.setattr(
        timeline, "_sources", lambda: (_source("invoice", (1, 4, 7)), broken)
    )
    assert _page(_ctx("money.read", "tickets.read")) == [
        "ticket:unreadable",
        "invoice:invoice-7",
        "change:c1",
        "invoice:invoice-4",
        "invoice:invoice-1",
    ]
    # nothing is said of a source to somebody who may not read its records
    assert "ticket:unreadable" not in _page(_ctx("money.read"))


def test_where_a_source_is_read_no_further_it_says_so(
    lists: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(timeline, "PIECE", 2)
    monkeypatch.setattr(timeline, "MOST", 2)
    ctx = _ctx("money.read")
    assert _page(ctx) == [
        "invoice:invoice-7",
        "change:c1",
        "invoice:invoice-4",
        "invoice:!older",
    ]
    # a page filled before the limit says nothing yet
    assert _page(ctx, 2) == ["invoice:invoice-7", "change:c1"]
    # nor is it said where no more than that was there
    monkeypatch.setattr(timeline, "MOST", 4)
    assert "invoice:!older" not in _page(ctx)


def test_each_line_links_to_its_record(lists: object) -> None:
    entries = timeline.lines(_ctx("money.read"), ACCOUNT, _own, limit=1, offset=0)
    assert entries[0].link is not None
    assert (entries[0].link.kind, entries[0].link.id) == ("invoice", "invoice-7")


def test_another_organisations_account_says_nothing(lists: object) -> None:
    assert timeline.lines(_ctx(), uuid.uuid4(), _own, limit=5, offset=0) == ()


@pytest.mark.parametrize(
    ("bounced", "left", "said"),
    [(False, "0", "Received"), (True, "0", "Bounced"), (True, "40", "Part bounced")],
)
def test_a_payment_that_did_not_come_in_no_longer_says_received(
    monkeypatch: pytest.MonkeyPatch, bounced: bool, left: str, said: str
) -> None:
    rows = [(uuid.uuid4(), _at(1), "NGN", Decimal(100), bounced)]
    db = SimpleNamespace(execute=lambda _q: rows, get_one=lambda *_: object())
    monkeypatch.setattr(
        money_back,
        "left_after_bounce",
        stand_in(money_back.left_after_bounce, lambda *_: Decimal(left)),
    )
    account = timeline.Account(TENANT, ACCOUNT, PARTY)
    (line,) = customers_link.PAYMENTS.moments(db, account, 10, 0)  # type: ignore[arg-type]
    assert line.badge == said


def test_a_service_says_its_state_in_the_pages_words() -> None:
    rows = [
        (
            uuid.uuid4(),
            uuid.uuid4(),
            _at(1),
            "Fibre 50",
            ServiceStatus.ACTIVE,
            ServiceStatus.SUSPENDED,
        )
    ]
    db = SimpleNamespace(execute=lambda _q: rows)
    account = timeline.Account(TENANT, ACCOUNT, PARTY)
    (line,) = service_events.STATES.moments(db, account, 10, 0)  # type: ignore[arg-type]
    assert line.text == "Fibre 50: Active to Suspended"
    assert line.badge == "Suspended"
