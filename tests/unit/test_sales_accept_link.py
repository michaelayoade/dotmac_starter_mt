"""A link accepts only a sent quote that hasn't run out, under a typed name."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_kernel.access_links import LinkRefused
from dotmac_kernel.commands import Locked
from dotmac_kernel.record_actions import Act, wired_commands
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_sales import accept_link, definitions
from dotmac_sales.contracts import QuoteStatus
from dotmac_sales.manifest import module
from dotmac_sales.models import Quote

_T = UUID(int=1)


def _quote(status: str = "sent", ends: int = 1) -> SimpleNamespace:
    return SimpleNamespace(
        tenant_id=_T,
        status=status,
        expires_at=datetime.now(UTC) + timedelta(days=ends),
    )


@pytest.mark.parametrize(
    ("quote", "is_open"),
    [
        (_quote(), True),
        (_quote(status="draft"), False),
        (_quote(status="accepted"), False),
        (_quote(ends=-1), False),
        (None, False),
    ],
)
def test_only_a_sent_quote_in_time_shows(
    quote: SimpleNamespace | None, is_open: bool
) -> None:
    assert accept_link._open(quote, _T) is is_open


@pytest.mark.parametrize(("name", "status"), [("  ", "sent"), ("Ada", "draft")])
def test_no_name_or_no_longer_open_accepts_nothing(name: str, status: str) -> None:
    db = SimpleNamespace(scalar=lambda _q: _quote(status=status))
    with pytest.raises(LinkRefused):
        accept_link._accept(db, _T, UUID(int=2), {"name": name})


@pytest.mark.parametrize(
    ("kept", "read"), [(b"%PDF", (b"%PDF", "application/pdf")), (None, None)]
)
def test_the_page_gives_the_pdf_as_sent_or_nothing(
    monkeypatch: pytest.MonkeyPatch,
    kept: bytes | None,
    read: tuple[bytes, str] | None,
) -> None:
    monkeypatch.setattr(accept_link, "PDF", [lambda *a: kept])
    assert accept_link._pdf(None, _T, UUID(int=2)) == read


def test_back_to_draft_ends_the_quotes_links(monkeypatch: pytest.MonkeyPatch) -> None:
    ended: list[dict[str, object]] = []
    monkeypatch.setattr(definitions, "_own", lambda *a: _quote())
    monkeypatch.setattr(definitions.service, "transition_quote", lambda *a, **k: None)
    monkeypatch.setattr(
        definitions,
        "end_links",
        stand_in(definitions.end_links, lambda _db, **k: ended.append(k)),
    )
    ctx = SimpleNamespace(db=None, tenant_id=_T)
    definitions._to(QuoteStatus.DRAFT)(ctx, UUID(int=2), "", {})
    assert ended == [
        {"tenant_id": _T, "purpose": purpose, "record_id": UUID(int=2)}
        for purpose in (accept_link.PURPOSE, accept_link.MAILED_PURPOSE)
    ]


@pytest.mark.parametrize(
    ("provisional", "said"),
    [(False, "USD 107.50"), (True, "USD 107.50 (provisional)")],
)
def test_the_total_says_its_currency_and_whether_it_is_final(
    provisional: bool, said: str
) -> None:
    quote = _quote()
    for name in accept_link._FIELDS:
        if not hasattr(quote, name):
            setattr(quote, name, None)
    quote.total, quote.currency = "107.50", "USD"
    quote.price_provisional = provisional
    db = SimpleNamespace(get=lambda *a: quote)
    assert accept_link._show(db, _T, UUID(int=2))["total"] == said


@pytest.mark.parametrize(
    ("own_enquiry", "since"),
    [
        (True, accept_link._AT_ONCE),
        (False, datetime(2026, 1, 1, tzinfo=UTC)),
    ],
)
def test_only_an_address_they_gave_themselves_needs_no_wait(
    monkeypatch: pytest.MonkeyPatch, own_enquiry: bool, since: datetime
) -> None:
    monkeypatch.setattr(accept_link, "ADDRESS", [lambda *a: None])
    monkeypatch.setattr(accept_link, "_party", lambda *a: UUID(int=3))
    monkeypatch.setattr(
        accept_link,
        "email_address",
        stand_in(accept_link.email_address, lambda *a: "ada@example.com"),
    )
    monkeypatch.setattr(accept_link, "_made_by_their_enquiry", lambda *a: own_enquiry)
    monkeypatch.setattr(
        accept_link, "_held_since", lambda *a: datetime(2026, 1, 1, tzinfo=UTC)
    )
    db = SimpleNamespace(get=lambda *a: _quote())
    held = accept_link._mailed_to(db, _T, UUID(int=2))
    assert (held.address, held.since) == ("ada@example.com", since)


def test_a_confirmed_address_keeps_the_code(monkeypatch: pytest.MonkeyPatch) -> None:
    confirmed = accept_link.HeldAddress("kept@example.com", accept_link._AT_ONCE)
    monkeypatch.setattr(accept_link, "_made_by_their_enquiry", lambda *a: False)
    monkeypatch.setattr(accept_link, "ADDRESS", [lambda *a: confirmed])
    monkeypatch.setattr(accept_link, "_party", lambda *a: UUID(int=3))
    monkeypatch.setattr(
        accept_link,
        "email_address",
        stand_in(accept_link.email_address, lambda *a: "new@example.com"),
    )
    db = SimpleNamespace(get=lambda *a: _quote())
    assert accept_link._mailed_to(db, _T, UUID(int=2)) == confirmed


def test_a_link_handed_over_proves_nothing() -> None:
    assert accept_link.ACCEPT.proved is None
    assert accept_link.MAILED.proved is accept_link._proved


@pytest.mark.parametrize(("came_in_by_it", "recorded"), [(True, 1), (False, 0)])
def test_only_an_address_they_came_in_by_is_recorded_as_confirmed(
    monkeypatch: pytest.MonkeyPatch, came_in_by_it: bool, recorded: int
) -> None:
    done: list[object] = []
    monkeypatch.setattr(accept_link, "_party", lambda *a: UUID(int=3))
    monkeypatch.setattr(accept_link, "_made_by_their_enquiry", lambda *a: came_in_by_it)
    monkeypatch.setattr(
        accept_link, "record_own_confirmation", lambda *a, **k: done.append(k)
    )
    db = SimpleNamespace(get=lambda *a: _quote())
    accept_link._proved(db, _T, UUID(int=2), "a@example.test")
    assert len(done) == recorded


@pytest.mark.parametrize(
    ("merge", "point", "made"),
    [(None, UUID(int=5), True), (None, None, False), (UUID(int=4), None, False)],
)
def test_at_once_needs_the_enquirys_own_save_and_no_merge(
    merge: UUID | None, point: UUID | None, made: bool
) -> None:
    merged = [] if merge is None else [merge]
    db = SimpleNamespace(scalar=lambda _q: point, scalars=lambda _q: merged)
    quote = SimpleNamespace(lead_id=UUID(int=6))
    assert (
        accept_link._made_by_their_enquiry(db, _T, quote, UUID(int=3), "a@example.test")
        is made
    )


@pytest.mark.parametrize(("closed", "kept"), [(False, "Ada Obi"), (True, None)])
def test_the_typed_name_stands_on_the_quote(
    monkeypatch: pytest.MonkeyPatch, closed: bool, kept: str | None
) -> None:
    quote = _quote(status="accepted" if closed else "sent")
    quote.accepted_typed_name = None
    seen = SimpleNamespace(person_id=UUID(int=3), link_id=UUID(int=9), purpose="p")
    monkeypatch.setattr(accept_link, "visit", lambda: seen)
    monkeypatch.setattr(accept_link, "_pdf", lambda *a: (b"%PDF", "application/pdf"))
    monkeypatch.setattr(accept_link, "carry_on_ground", lambda *a, **k: None)
    monkeypatch.setattr(accept_link, "write_audit_event", lambda *a, **k: None)
    db = SimpleNamespace(scalar=lambda _q: quote)
    if closed:
        with pytest.raises(LinkRefused):
            accept_link._accept(db, _T, UUID(int=2), {"name": "Ada Obi"})
    else:
        accept_link._accept(db, _T, UUID(int=2), {"name": " Ada Obi "})
    assert quote.accepted_typed_name == kept


@pytest.mark.parametrize(("came_in_by_it", "at_once"), [(True, True), (False, False)])
def test_proving_the_enquirys_address_starts_no_new_wait(
    monkeypatch: pytest.MonkeyPatch, came_in_by_it: bool, at_once: bool
) -> None:
    just_now = datetime.now(UTC)
    confirmed = accept_link.HeldAddress("ada@example.com", just_now)
    monkeypatch.setattr(accept_link, "ADDRESS", [lambda *a: confirmed])
    monkeypatch.setattr(accept_link, "_party", lambda *a: UUID(int=3))
    monkeypatch.setattr(accept_link, "_made_by_their_enquiry", lambda *a: came_in_by_it)
    db = SimpleNamespace(get=lambda *a: _quote())
    held = accept_link._mailed_to(db, _T, UUID(int=2))
    assert held.address == "ada@example.com"
    assert held.since == (accept_link._AT_ONCE if at_once else just_now)


@pytest.mark.parametrize("code", ["accept_by_link", "accept_choice"])
def test_the_step_the_link_carries_out_gives_a_list(
    monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    """D-2459: beside the stand-in for ``carry_on_ground`` above: the command as
    it is wired, whose rule's answer the road makes a list of. The whole road is
    walked in tests/scenarios/test_prospect_accepts.py and test_plan_choice.py."""
    person = UUID(int=3)
    quote = _quote(status="sent" if code == "accept_by_link" else "draft")
    quote.id, quote.lead_id = UUID(int=2), UUID(int=6)
    db = SimpleNamespace(get=lambda *_: SimpleNamespace(party_id=person))
    accepted: list[UUID] = []

    def accept(_ctx: object, _quote: object, by: UUID, **_: object) -> None:
        accepted.append(by)

    monkeypatch.setattr(definitions, "_loaded_again", lambda _quote: db)
    monkeypatch.setattr(definitions, "accept_online", accept)
    locked = Locked({Quote: [quote]}, str(person), _T)
    command = next(
        c for c in wired_commands() if c.name == f"{module.code}.quote.{code}"
    )
    added = command.rule(locked, Act(quote.id), datetime.now(UTC))
    assert added == [] and accepted == [person]
    assert quote.status == "accepted"
