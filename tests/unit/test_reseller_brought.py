"""A reseller's lead becomes that reseller's customer at acceptance (not run)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_reseller_management import sales_link


@pytest.mark.parametrize(
    ("brought", "ours", "refused", "said"),
    [
        (None, False, None, []),
        ("reseller", False, None, [sales_link.BROUGHT]),
        ("reseller", False, sales_link.service.Conflict, [sales_link.KEPT]),
        ("reseller", False, sales_link.service.InvalidTransition, [sales_link.KEPT]),
        # ours already: a word on a lead gives them to nobody
        ("reseller", True, None, [sales_link.KEPT]),
    ],
)
def test_only_somebody_new_is_bound_to_who_brought_them(
    monkeypatch: pytest.MonkeyPatch,
    brought: str | None,
    ours: bool,
    refused: type[Exception] | None,
    said: list[str],
) -> None:
    reseller = None if brought is None else uuid4()
    order = SimpleNamespace(
        id=uuid4(), quote_id=uuid4(), customer_ref=uuid4(), number="SO-1"
    )
    bound: list = []
    audited: list[str] = []
    told: list[str] = []

    def bind(_db, *, scope, command, recorded_at):  # type: ignore[no-untyped-def]
        if refused is not None:
            raise refused("no")
        bound.append((command.account_id, command.customer_account_ref))

    monkeypatch.setattr(sales_link.service, "bind_customer_account", bind)
    monkeypatch.setattr(
        sales_link, "_was_ours", stand_in(sales_link._was_ours, lambda *a: ours)
    )
    monkeypatch.setattr(
        sales_link, "_links", stand_in(sales_link._links, lambda *a: [])
    )
    monkeypatch.setattr(
        sales_link,
        "not_linked",
        stand_in(sales_link.not_linked, lambda *a: told.append(a[3])),
    )
    monkeypatch.setattr(
        sales_link, "write_audit_event", lambda _db, **k: audited.append(k["action"])
    )
    row = (reseller, "2026-03-01")
    db = SimpleNamespace(execute=lambda _q: SimpleNamespace(first=lambda: row))
    sales_link.bring(db, uuid4(), order)
    assert audited == said
    assert len(told) == said.count(sales_link.KEPT)
    assert bound == (
        [(reseller, str(order.customer_ref))] if said == [sales_link.BROUGHT] else []
    )


def test_the_list_and_button_are_supplied_to_sales() -> None:
    from dotmac_sales import definitions, module

    given = {c.point: c.entry.target for c in sales_link.module.contributions}
    assert given == {
        definitions.SOLD_TO_POINT: sales_link.bring,
        definitions.RESELLER_UNLINKED_POINT: sales_link.unlinked,
        definitions.RESELLER_WOULD_SEE_POINT: sales_link.would_see,
        definitions.RESELLER_LINK_POINT: sales_link.link,
    }
    assert set(given) <= {point.name for point in module.extension_points}
    action = definitions.ORDER.kind.declared.spec.action("link_reseller")
    assert action.applies_to({"reseller_link": "Not linked"})
    assert not action.applies_to({})


def test_an_ended_link_is_not_offered_and_ours_are_apart() -> None:
    def said(ours: bool | None) -> str:
        return str(sales_link.unlinked(uuid4(), ours))

    # any link, ended or not, keeps the order off
    assert "ended_at" not in said(None)
    assert said(True) != said(False)


def test_the_press_asks_the_right_itself() -> None:
    ctx = SimpleNamespace(can=lambda _right: False)
    with pytest.raises(sales_link.SaidRefusal):
        sales_link.link(ctx, uuid4())


@pytest.mark.parametrize("ended", [True, False])
def test_a_second_order_after_an_ended_link_does_not_link_again(
    monkeypatch: pytest.MonkeyPatch, ended: bool
) -> None:
    order = SimpleNamespace(
        id=uuid4(), quote_id=uuid4(), customer_ref=uuid4(), number="SO-2"
    )
    bound: list[str] = []
    told: list[str] = []
    links = [(order.customer_ref, "2026-04-01" if ended else None)]
    monkeypatch.setattr(
        sales_link, "_links", stand_in(sales_link._links, lambda *a: links)
    )
    monkeypatch.setattr(
        sales_link, "_was_ours", stand_in(sales_link._was_ours, lambda *a: False)
    )
    monkeypatch.setattr(
        sales_link,
        "_bind",
        stand_in(sales_link._bind, lambda *a: bound.append("x") or ("b", "")),
    )
    monkeypatch.setattr(
        sales_link,
        "not_linked",
        stand_in(sales_link.not_linked, lambda *a: told.append(a[3])),
    )
    monkeypatch.setattr(sales_link, "write_audit_event", lambda _db, **k: None)
    row = (uuid4(), "2026-03-01")
    db = SimpleNamespace(execute=lambda _q: SimpleNamespace(first=lambda: row))
    sales_link.bring(db, uuid4(), order)
    assert bool(bound) is not ended
    assert told == ([f"{sales_link.ENDED}; {sales_link.BY_HAND}"] if ended else [])


def test_the_pages_look_up_the_rights_the_buttons_ask(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # without these nobody is offered either button, a super administrator too
    from dotmac_sales import definitions

    monkeypatch.setattr(definitions, "partner", lambda point: sales_link.link)
    assert "reseller_management.customer.change" in definitions.ORDER.asks_rights()
