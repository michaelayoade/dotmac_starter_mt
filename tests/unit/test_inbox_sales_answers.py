"""What counts as an answer, for sales and for the inbox's own figure: only
what a person really sent."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_inbox import Direction, facts
from dotmac_inbox.screens import sales_answers
from dotmac_kernel.testing.stand_ins import stand_in

_T = UUID(int=1)
_C = UUID(int=2)
_WHO = UUID(int=3)
_AT = datetime(2026, 12, 27, 9, tzinfo=UTC)


def _message(n: int, channel: str = "whatsapp") -> SimpleNamespace:
    return SimpleNamespace(
        id=UUID(int=10 + n),
        channel=channel,
        author_id=_WHO,
        occurred_at=_AT + timedelta(minutes=n),
    )


def _answers(
    monkeypatch: pytest.MonkeyPatch,
    written: list[SimpleNamespace],
    status: dict[str, str],
    asked: datetime | None = _AT,
) -> tuple[datetime | None, tuple[UUID, UUID, datetime] | None]:
    monkeypatch.setattr(facts, "_last", stand_in(facts._last, lambda *a: None))
    monkeypatch.setattr(
        facts,
        "find_dispatch_by_key",
        lambda _db, _t, key: (
            SimpleNamespace(status=status[key], terminal_at=None)
            if key in status
            else None
        ),
    )
    db = SimpleNamespace(
        get=lambda *a: SimpleNamespace(tenant_id=_T),
        scalar=lambda _q: asked,
        scalars=lambda _q: written,
    )
    return sales_answers.conversation_answers(db, _T, str(_C))


def test_a_website_chat_answer_counts_as_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said = _message(1, "webchat")
    assert _answers(monkeypatch, [said], {}) == (
        _AT,
        (said.id, _WHO, said.occurred_at),
    )


@pytest.mark.parametrize("status", [None, "pending", "failed", "dead", "suppressed"])
def test_what_was_not_sent_is_no_answer(
    monkeypatch: pytest.MonkeyPatch, status: str | None
) -> None:
    said = _message(1)
    held = {} if status is None else {f"inbox:{said.id}": status}
    assert _answers(monkeypatch, [said], held) == (_AT, None)


def test_the_first_really_sent_one_is_taken(monkeypatch: pytest.MonkeyPatch) -> None:
    # a visit's writing is left out by the query (`answers_them`)
    failed, sent = _message(1), _message(3)
    held = {
        f"inbox:{failed.id}": "failed",
        f"inbox:{sent.id}": "sent",
    }
    found = _answers(monkeypatch, [failed, sent], held)[1]
    assert found == (sent.id, _WHO, sent.occurred_at)


def test_a_send_that_worked_on_the_second_try(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said = _message(1)
    held = {f"inbox:{said.id}": "failed", f"inbox:{said.id}:again": "sent"}
    assert _answers(monkeypatch, [said], held)[1] is not None


def test_a_reply_that_went_later_counts_from_when_it_went(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    late, soon = _message(1), _message(3)
    monkeypatch.setattr(facts, "_last", stand_in(facts._last, lambda *a: None))
    went = {late.id: _AT + timedelta(days=3), soon.id: _AT + timedelta(minutes=4)}
    monkeypatch.setattr(facts, "went_at", lambda _db, _t, message: went[message.id])
    db = SimpleNamespace(scalar=lambda _q: _AT, scalars=lambda _q: [late, soon])
    assert facts.first_sent(db, _T, _C) == (_AT, soon, went[soon.id])
    db.scalars = lambda _q: [late]
    assert facts.first_sent(db, _T, _C)[2] == went[late.id]


@pytest.mark.parametrize(("status", "counts"), [("sent", False), ("failed", True)])
def test_an_answer_of_an_earlier_round_ends_it(
    monkeypatch: pytest.MonkeyPatch, status: str, counts: bool
) -> None:
    old, new = _message(-60), _message(1, "webchat")
    monkeypatch.setattr(facts, "_last", stand_in(facts._last, lambda *a: _AT))
    monkeypatch.setattr(
        facts,
        "find_dispatch_by_key",
        stand_in(
            facts.find_dispatch_by_key,
            lambda *a: SimpleNamespace(status=status, terminal_at=None),
        ),
    )
    found = iter([[new], [old]])
    db = SimpleNamespace(
        get=lambda *a: SimpleNamespace(tenant_id=_T),
        scalar=lambda _q: _AT,
        scalars=lambda _q: next(found),
    )
    answer = sales_answers.conversation_answers(db, _T, str(_C))[1]
    assert (answer is not None) is counts


def test_the_hours_of_a_conversation_count_only_what_went(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked, failed, late, again = (_message(n) for n in (0, 1, 2, 3))
    asked.direction = again.direction = Direction.INBOUND.value
    failed.direction = late.direction = Direction.OUTBOUND.value
    went = {failed.id: None, late.id: _AT + timedelta(days=2)}
    monkeypatch.setattr(facts, "went_at", lambda _db, _t, message: went[message.id])
    db = SimpleNamespace(scalars=lambda _q: [asked, failed, late, again])
    assert facts._said(db, _T, _C, None) == [
        (Direction.INBOUND.value, asked.occurred_at),
        (Direction.INBOUND.value, again.occurred_at),
        (Direction.OUTBOUND.value, went[late.id]),
    ]


def test_nothing_where_the_customer_never_wrote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _answers(monkeypatch, [_message(1, "webchat")], {}, None) == (None, None)


@pytest.mark.parametrize(("status", "counted"), [("failed", 0), ("sent", 1)])
def test_the_figure_counts_a_message_once_it_went(
    monkeypatch: pytest.MonkeyPatch, status: str, counted: int
) -> None:
    said = _message(1)
    noted: list[tuple[object, ...]] = []
    monkeypatch.setattr(facts, "_last", stand_in(facts._last, lambda *a: None))
    monkeypatch.setattr(
        facts,
        "find_dispatch_by_key",
        stand_in(
            facts.find_dispatch_by_key,
            lambda *a: SimpleNamespace(status=status, terminal_at=None),
        ),
    )
    monkeypatch.setattr(
        facts,
        "answered",
        stand_in(facts.answered, lambda _db, *a: noted.append(a) or True),
    )
    found = iter([[_C], [said]])
    db = SimpleNamespace(
        get=lambda *a, **k: None,
        scalar=lambda _q: _AT,
        scalars=lambda _q: _Rows(next(found)),
    )
    assert facts.count_sent(db, _T, _AT) == counted
    assert noted == ([(_T, _C, _WHO, said.occurred_at)] if counted else [])


class _Rows(list[object]):
    def all(self) -> list[object]:
        return list(self)
