"""An answer sent from the Inbox is the lead's first contact, once."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_sales import answered, intake

_T = UUID(int=1)
_L = UUID(int=2)
# recent: an answer older than the setting counts nothing
_AT = datetime.now(UTC) - timedelta(hours=2)


def _said(n: int) -> tuple[UUID, UUID, datetime]:
    return UUID(int=10 + n), UUID(int=20 + n), _AT + timedelta(minutes=n)


def _note(
    monkeypatch: pytest.MonkeyPatch,
    *,
    lead: UUID | None = _L,
    counted: UUID | None = None,
    answers: dict[str, tuple[UUID, UUID, datetime] | None] | None = None,
) -> tuple[bool, list[dict[str, object]]]:
    answers = {"a": _said(5), "b": _said(1)} if answers is None else answers
    noted: list[dict[str, object]] = []
    monkeypatch.setattr(answered, "_asked", lambda: object())
    monkeypatch.setattr(answered, "resolve", lambda *a, **k: 7)
    monkeypatch.setattr(answered, "said", lambda _db, _t, ref: (None, answers[ref]))
    monkeypatch.setattr(answered.moments, "note", lambda _db, **k: noted.append(k))
    found = iter([lead, counted])
    db = SimpleNamespace(
        scalar=lambda _q: next(found), scalars=lambda _q: list(answers)
    )
    return answered.note(db, _T, _L), noted


def test_the_earliest_answer_is_the_contact(monkeypatch: pytest.MonkeyPatch) -> None:
    did, noted = _note(monkeypatch)
    message, author, at = _said(1)
    assert did
    assert noted == [
        {
            "tenant_id": _T,
            "lead_id": _L,
            "moment": "contacted",
            "at": at,
            "by_id": author,
            "about_id": message,
        }
    ]


@pytest.mark.parametrize(
    "case",
    [{"lead": None}, {"counted": _L}, {"answers": {"a": None}}],
    ids=["won-or-lost", "counted-already", "nothing-sent"],
)
def test_nothing_is_counted(
    monkeypatch: pytest.MonkeyPatch, case: dict[str, object]
) -> None:
    assert _note(monkeypatch, **case) == (False, [])  # type: ignore[arg-type]


def test_an_answer_older_than_the_setting_counts_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = (UUID(int=11), UUID(int=21), _AT - timedelta(days=8))
    assert _note(monkeypatch, answers={"a": old, "b": _said(1)}) == (False, [])


def test_without_an_inbox_nothing_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(answered, "_asked", lambda: None)
    assert answered.note(None, _T, _L) is False  # type: ignore[arg-type]
    assert answered.said(None, _T, "a") == (None, None)  # type: ignore[arg-type]


def test_the_setting_off_counts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(answered, "_asked", lambda: lambda *a: pytest.fail("asked"))
    monkeypatch.setattr(answered, "resolve", lambda *a, **k: False)
    assert answered.said(None, _T, "a") == (None, None)  # type: ignore[arg-type]


def test_a_lead_from_a_conversation_takes_the_first_messages_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kept: dict[str, object] = {}
    noted: list[UUID] = []

    def capture(_db: object, **said: object) -> UUID:
        kept.update(said)
        return UUID(int=9)

    monkeypatch.setattr(intake, "capture_enquiry", capture)
    monkeypatch.setattr(intake, "_asked", lambda _point: ())
    monkeypatch.setattr(intake.answered, "said", lambda *a: (_AT, None))
    monkeypatch.setattr(
        intake.answered, "note", lambda _db, _t, lead: noted.append(lead)
    )
    later = _AT + timedelta(hours=3)
    ctx = SimpleNamespace(
        db=SimpleNamespace(scalar=lambda _q: _L), tenant_id=_T, actor_id=_T, now=later
    )
    intake._make(ctx, UUID(int=8), {"conversation_ref": "a", "name": "Ada"})
    assert (kept["received_at"], kept["consent_at"], noted) == (_AT, later, [_L])
