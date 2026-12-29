"""'Lost' asks whether the sent quotes are withdrawn: yes unless unticked, by the
quote's own step, and only for who may reject a quote."""

from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_kernel.audit_record import _steps_by_action
from dotmac_kernel.doctype import kind_of
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_sales import definitions, settings
from dotmac_sales.contracts import QuoteStatus
from dotmac_sales.models import Lead, Quote

_T = UUID(int=1)
_SENT = [UUID(int=7), UUID(int=8)]


@pytest.fixture(autouse=True)
def _as_in_a_command() -> object:
    """The step runs inside its own command, which holds the table open."""
    with _steps_by_action([Lead.__table__]):
        yield


def _lead(status: str = "new") -> SimpleNamespace:
    return SimpleNamespace(
        id=UUID(int=2), status=status, lost_at=None, reason_lost=None
    )


def _setup(
    monkeypatch: pytest.MonkeyPatch,
    lead: SimpleNamespace,
    sent: list[UUID],
    *,
    may: bool = True,
    by_setting: bool = True,
) -> tuple[SimpleNamespace, list[tuple[UUID, str]]]:
    rejected: list[tuple[UUID, str]] = []
    monkeypatch.setattr(definitions, "_own", lambda *a: lead)
    monkeypatch.setattr(definitions, "resolve", lambda *a, **k: by_setting)
    monkeypatch.setattr(definitions, "write_audit_event", lambda *a, **k: None)
    monkeypatch.setattr(
        definitions,
        "_supplied",
        lambda *a: lambda _c, quote, why, _v: rejected.append((quote, why)),
    )
    db = SimpleNamespace(
        flush=lambda: None,
        scalars=lambda _q: SimpleNamespace(all=lambda: list(sent)),
    )
    ctx = SimpleNamespace(db=db, tenant_id=_T, actor_id="a", can=lambda _r: may)
    return ctx, rejected


@pytest.mark.parametrize("answer", [True, "1", None])
def test_the_sent_quotes_are_withdrawn_with_the_reason(
    monkeypatch: pytest.MonkeyPatch, answer: object
) -> None:
    lead = _lead()
    ctx, rejected = _setup(monkeypatch, lead, _SENT)
    values = {} if answer is None else {"withdraw_quotes": answer}
    definitions._lose(ctx, lead.id, "Too dear", values)
    assert lead.status == "lost"
    assert rejected == [(quote, "Lead lost: Too dear") for quote in _SENT]


@pytest.mark.parametrize("answer", [False, "0"])
def test_unticked_leaves_the_quotes_open(
    monkeypatch: pytest.MonkeyPatch, answer: object
) -> None:
    lead = _lead()
    ctx, rejected = _setup(monkeypatch, lead, _SENT, may=False)
    definitions._lose(ctx, lead.id, "Too dear", {"withdraw_quotes": answer})
    assert (lead.status, rejected) == ("lost", [])


def test_no_answer_follows_the_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    lead = _lead()
    ctx, rejected = _setup(monkeypatch, lead, _SENT, by_setting=False)
    definitions._lose(ctx, lead.id, "Too dear", {})
    assert rejected == []


def test_who_may_not_reject_a_quote_is_told(monkeypatch: pytest.MonkeyPatch) -> None:
    lead = _lead()
    ctx, rejected = _setup(monkeypatch, lead, _SENT, may=False)
    with pytest.raises(ActionRefused) as refused:
        definitions._lose(ctx, lead.id, "Too dear", {"withdraw_quotes": True})
    assert refused.value.word == definitions._MAY_NOT_WITHDRAW
    assert rejected == []


def test_a_lead_without_a_sent_quote_needs_no_quote_right(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lead = _lead()
    ctx, _ = _setup(monkeypatch, lead, [], may=False)
    definitions._lose(ctx, lead.id, "Too dear", {"withdraw_quotes": True})
    assert lead.status == "lost"


def test_a_second_press_finds_the_lead_lost(monkeypatch: pytest.MonkeyPatch) -> None:
    lead = _lead("lost")
    ctx, rejected = _setup(monkeypatch, lead, _SENT)
    with pytest.raises(ActionRefused):
        definitions._lose(ctx, lead.id, "Too dear", {})
    assert rejected == []


def test_a_rejected_quotes_links_end(monkeypatch: pytest.MonkeyPatch) -> None:
    ended: list[str] = []
    quote = SimpleNamespace(lines=[object()])
    monkeypatch.setattr(definitions, "_own", lambda *a: quote)
    monkeypatch.setattr(definitions.service, "transition_quote", lambda *a, **k: None)
    monkeypatch.setattr(
        definitions,
        "end_links",
        stand_in(definitions.end_links, lambda _db, **k: ended.append(k["purpose"])),
    )
    ctx = SimpleNamespace(db=None, tenant_id=_T)
    definitions._to(QuoteStatus.REJECTED)(ctx, UUID(int=7), "", {})
    assert ended == ["sales.quote_accept", "sales.quote_mailed"]


def test_the_question_opens_ticked_and_is_written_with_the_quotes() -> None:
    assert settings.LOST_WITHDRAWS_QUOTES.default is True
    found = kind_of(Lead.__table__)
    assert found is not None
    lost = next(a for a in found.lifecycle.actions if a.code == "lost")
    assert lost.optional == ("withdraw_quotes",)
    db = SimpleNamespace(scalars=lambda _q: SimpleNamespace(all=lambda: _SENT))
    assert definitions._quotes_of_lead(db, _T, UUID(int=2)) == {Quote: _SENT}
