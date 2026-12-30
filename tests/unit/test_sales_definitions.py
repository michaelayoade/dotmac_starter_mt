"""Sales as its definitions say it: statuses, actions, rights and no typed order."""

from __future__ import annotations

from dotmac_kernel import record_actions
from dotmac_kernel.doctype import kind_of
from dotmac_sales.contracts import LeadStatus, QuoteStatus
from dotmac_sales.definitions import LEAD, ORDER, QUOTE
from dotmac_sales.manifest import module
from dotmac_sales.models import Lead, OrderStatus, Quote, SalesOrder
from dotmac_sales.settings import SPECS


def _steps(model: type) -> dict[str, tuple[tuple[str, ...], str, str]]:
    found = kind_of(model.__table__)
    assert found is not None
    return {
        item.code: (item.from_states, item.to, item.right)
        for item in found.lifecycle.actions
    }


def test_only_an_accepted_quote_wins_a_lead() -> None:
    assert LeadStatus.WON not in {to for _, to, _ in _steps(Lead).values()}
    assert _steps(Lead)["reopen"][:2] == (("lost",), "new")


def test_an_accepted_quote_has_no_step_out_and_only_a_sent_one_is_accepted() -> None:
    steps = _steps(Quote)
    assert steps["accept"][0] == (QuoteStatus.SENT,)
    assert all(QuoteStatus.ACCEPTED not in start for start, _, _ in steps.values())


def test_every_step_has_its_own_right() -> None:
    rights = [
        right
        for model in (Lead, Quote, SalesOrder)
        for _, _, right in _steps(model).values()
    ]
    assert len(rights) == len(set(rights))
    assert set(rights) <= {item.code for item in module.permissions}


def test_an_order_is_typed_by_nobody() -> None:
    assert ORDER.kind.create is None
    # its steps are carried by the module and refuse until Billing can
    assert set(_steps(SalesOrder)) == {"take_deposit", "charge", "cancel"}
    assert [member.value for member in OrderStatus] == [
        "waiting_payment",
        "confirmed",
        "cancelled",
    ]
    assert LEAD.kind.create is not None and QUOTE.kind.create is not None


def test_lost_and_reopen_are_the_modules_own_commands() -> None:
    assert record_actions._OWN[(Lead, "lost")].run
    assert record_actions._OWN[(Lead, "reopen")].run


def test_accepting_asks_how_it_was_agreed() -> None:
    found = kind_of(Quote.__table__)
    assert found is not None
    accept = next(a for a in found.lifecycle.actions if a.code == "accept")
    assert accept.sets == ("how_agreed", "agreed_on")


def test_no_setting_that_nothing_reads() -> None:
    assert [spec.key for spec in SPECS] == ["lead_dedup"]


def test_a_customer_and_a_quote_show_what_sales_holds_of_them() -> None:
    lists = {item.code: {f.key for f in item.filters} for item in module.lists}
    assert [(r.of, r.key) for r in module.relations] == [
        ("customer", "quotes"),
        ("customer", "orders"),
        ("quote", "order"),
    ]
    for relation in module.relations:
        assert relation.filter in lists[relation.list_code], relation.key
