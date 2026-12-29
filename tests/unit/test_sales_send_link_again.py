"""'Send the accept link again': mailed only, a new link each time, within the
kernel's limit, and nothing where no link may be made."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_sales import accept_link, definitions, papers

_T = UUID(int=1)
_Q = UUID(int=2)


def _ctx(status: str = "sent") -> SimpleNamespace:
    quote = SimpleNamespace(id=_Q, tenant_id=_T, status=status, number="Q-1")
    db = SimpleNamespace(scalar=lambda _q: quote)
    return SimpleNamespace(db=db, tenant_id=_T)


def _ready(
    monkeypatch: pytest.MonkeyPatch,
    *,
    link: str = "/l#t",
    often: bool = False,
    made: int = 1,
) -> list[dict[str, object]]:
    told: list[dict[str, object]] = []
    monkeypatch.setattr(accept_link, "sent_too_often", lambda *a: often)
    monkeypatch.setattr(accept_link, "mail_link", lambda *a: link)
    monkeypatch.setattr(
        papers, "_recipient", lambda *a: SimpleNamespace(id=UUID(int=3))
    )

    def raised(_db: object, _tenant: object, notice: object, **said: object) -> int:
        told.append(said)
        return made

    monkeypatch.setattr(papers, "raise_notice", raised)
    return told


def test_the_link_goes_by_mail_to_the_customer_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    told = _ready(monkeypatch)
    assert papers._send_link_again(_ctx(), _Q) is None
    assert told[0]["audiences"] == {"recipient": (UUID(int=3),)}
    assert told[0]["values"] == {"number": "Q-1", "link": "/l#t"}


def test_a_second_press_is_its_own_message(monkeypatch: pytest.MonkeyPatch) -> None:
    told = _ready(monkeypatch)
    papers._send_link_again(_ctx(), _Q)
    papers._send_link_again(_ctx(), _Q)
    assert told[0]["key"] != told[1]["key"]


@pytest.mark.parametrize(
    ("status", "ready", "word"),
    [
        ("draft", {}, definitions._NOT_NOW),
        ("accepted", {}, definitions._NOT_NOW),
        ("sent", {"often": True}, definitions.LINK_TOO_OFTEN),
        ("sent", {"link": ""}, definitions.LINK_NOT_YET),
        ("sent", {"made": 0}, definitions.LINK_NOT_SENT),
    ],
)
def test_where_nothing_may_go_it_says_why(
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    ready: dict[str, object],
    word: object,
) -> None:
    _ready(monkeypatch, **ready)
    with pytest.raises(ActionRefused) as refused:
        papers._send_link_again(_ctx(status), _Q)
    assert refused.value.word == word


@pytest.mark.parametrize(("earlier", "too_often"), [(2, False), (3, True)])
def test_the_limit_counts_the_last_hours_links(
    monkeypatch: pytest.MonkeyPatch, earlier: int, too_often: bool
) -> None:
    now = datetime.now(UTC)
    links = [SimpleNamespace(created_at=now) for _ in range(earlier)]
    links += [SimpleNamespace(created_at=now - timedelta(hours=2))] * 5
    monkeypatch.setattr(
        accept_link, "links_of", stand_in(accept_link.links_of, lambda *a, **k: links)
    )
    monkeypatch.setattr(accept_link, "resolve", lambda *a, **k: 3)
    assert accept_link.sent_too_often(_ctx(), _Q) is too_often


@pytest.mark.parametrize(("status", "offered"), [("sent", True), ("draft", False)])
def test_it_is_offered_on_a_sent_quote_only(status: str, offered: bool) -> None:
    assert definitions._quote_sent({"status": status}) is offered


@pytest.mark.parametrize(
    ("confirmed", "said"),
    [
        (None, "ada@example.com (not confirmed)"),
        ("Ada@Example.com", "ada@example.com (confirmed)"),
        (
            "old@example.com",
            "ada@example.com (not confirmed). The accept code goes to old@example.com",
        ),
    ],
)
def test_the_page_says_where_the_quote_goes(
    monkeypatch: pytest.MonkeyPatch, confirmed: str | None, said: str
) -> None:
    held = None if confirmed is None else SimpleNamespace(address=confirmed)
    monkeypatch.setattr(accept_link, "ADDRESS", [lambda *a: held])
    monkeypatch.setattr(accept_link, "_party", lambda *a: UUID(int=3))
    monkeypatch.setattr(
        papers,
        "email_address",
        stand_in(papers.email_address, lambda *a: "ada@example.com"),
    )
    db = SimpleNamespace(scalars=lambda _q: [SimpleNamespace(id=_Q)])
    assert papers._goes_to(db, _T, [_Q]) == {_Q: said}


def test_only_who_sends_quotes_sees_the_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(definitions, "GOES_TO", [lambda *a: {_Q: "x"}])
    scope = SimpleNamespace(tenant_id=_T)
    for may, shown in ((True, {_Q: "x"}), (False, {})):
        viewer = SimpleNamespace(holds=lambda _r, may=may: may)
        assert definitions._goes_to(None, scope, [_Q], viewer) == shown
