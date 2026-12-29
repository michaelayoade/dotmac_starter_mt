"""An action that shows its answer first can be confirmed (D-1475).

The page shows the answer, then presses with its seal. The command confirms the
answer before it saves: the same answer is saved, another one is shown instead
and nothing is saved. Each command whose action shows an answer and did not
confirm it is pressed that way here; what it reads and writes is stood in for.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from dotmac_billing import invoice_draft, papers
from dotmac_collections import chasing_screens
from dotmac_inventory import ledger_choice
from dotmac_kernel import action_preview
from dotmac_kernel.action_preview import PreviewAsked, asking, calculated
from dotmac_kernel.lists import Worked
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import pay_back
from dotmac_sales import definitions as sales
from dotmac_services import pages as services
from dotmac_subscriptions import bill_on, handover
from dotmac_subscriptions import pages as subscriptions
from dotmac_workforce import assignment_rules

#: ``(command(ctx), how much was saved)``
Pressed = tuple[Callable[[Any], object], Callable[[], int]]


def _group_accounts(mp: pytest.MonkeyPatch, ctx: Any) -> Pressed:
    group = SimpleNamespace(id=uuid4())
    mp.setattr(ledger_choice, "_may", lambda ctx: True)
    mp.setattr(ledger_choice, "_group", lambda ctx, record_id, lock=False: group)
    mp.setattr(ledger_choice, "_choices", lambda ctx: [])
    return (
        lambda ctx: ledger_choice._choose(ctx, group.id, {}),
        lambda: ctx.db.flush.call_count,
    )


def _move_group(mp: pytest.MonkeyPatch, ctx: Any) -> Pressed:
    group = SimpleNamespace(id=uuid4(), parent=None)
    mp.setattr(ledger_choice, "_group", lambda ctx, record_id, lock=False: group)
    mp.setattr(ledger_choice, "groups_of", lambda db, tenant_id, parent: [])
    return (
        lambda ctx: ledger_choice._move_group(ctx, group.id, {}),
        lambda: ctx.db.flush.call_count,
    )


def _move_item(mp: pytest.MonkeyPatch, ctx: Any) -> Pressed:
    item = SimpleNamespace(category_id=None, stock_account=None)
    mp.setattr(ledger_choice, "_item", lambda ctx, record_id, lock=False: item)
    return (
        lambda ctx: ledger_choice._move_item(ctx, uuid4(), {}),
        lambda: ctx.db.flush.call_count,
    )


def _remind(mp: pytest.MonkeyPatch, ctx: Any) -> Pressed:
    sent: list[object] = []
    mp.setattr(chasing_screens, "_account", lambda ctx, record_id: uuid4())
    mp.setattr(
        chasing_screens.chasing,
        "open_case",
        stand_in(chasing_screens.chasing.open_case, lambda *a: None),
    )
    mp.setattr(
        chasing_screens.chasing,
        "remind_now",
        stand_in(chasing_screens.chasing.remind_now, lambda *a: sent.append(a) or ""),
    )
    return (
        lambda ctx: chasing_screens._remind(ctx, str(uuid4()), {}),
        lambda: len(sent),
    )


def _approve_pay_back(mp: pytest.MonkeyPatch, ctx: Any) -> Pressed:
    row = SimpleNamespace(asked_by="another", account_set_by="another")
    mp.setattr(pay_back, "_open", lambda ctx, record_id: row)
    return (
        lambda ctx: pay_back._approve(ctx, uuid4(), {}),
        lambda: int(hasattr(row, "approved_by")),
    )


def _bill_on(mp: pytest.MonkeyPatch, ctx: Any) -> Pressed:
    row = SimpleNamespace(contract_version_id=uuid4(), contract_line_key="a", number=1)
    mp.setattr(bill_on, "waiting", lambda db, tenant_id, one: [(None, row)])
    mp.setattr(bill_on, "billed_until", lambda db, tenant_id, row: (None, date.min))
    mp.setattr(
        bill_on,
        "company_midnight",
        stand_in(bill_on.company_midnight, lambda *a: ctx.now),
    )
    mp.setattr(bill_on, "SubscriptionLineCharge", SimpleNamespace)
    mp.setattr(bill_on, "write_audit_event", lambda *a, **k: None)
    values = {"from_day": "2030-02-01", "why": "agreed"}
    return (
        lambda ctx: bill_on.bill_on(ctx, uuid4(), values),
        lambda: ctx.db.add.call_count,
    )


def _take_over(mp: pytest.MonkeyPatch, ctx: Any) -> Pressed:
    moved: list[object] = []
    mp.setattr(subscriptions, "_take_over_allowed", lambda ctx: True)
    mp.setattr(
        subscriptions,
        "take_over",
        stand_in(subscriptions.take_over, lambda *a, **k: moved.append(a)),
    )
    values = {"new_customer": str(uuid4()), "why": "sold"}
    return (
        lambda ctx: subscriptions._take_over(ctx, uuid4(), values),
        lambda: len(moved),
    )


def _try_rules(mp: pytest.MonkeyPatch, ctx: Any) -> Pressed:
    return (
        lambda ctx: assignment_rules._nothing(ctx, str(uuid4()), {}),
        lambda: 0,
    )


def _send_statement(mp: pytest.MonkeyPatch, ctx: Any) -> Pressed:
    sent: list[object] = []
    mp.setattr(papers, "PAPERS", {})
    mp.setattr(papers, "_send", lambda ctx, paper: sent.append(paper) or True)
    papers._buttons("statement", lambda ctx, record_id, values: "paper")  # type: ignore[arg-type,return-value]
    send = papers.PAPERS["statement.send"]
    return lambda ctx: send(ctx, uuid4(), {}), lambda: len(sent)


def _copy_draft(mp: pytest.MonkeyPatch, ctx: Any) -> Pressed:
    ctx.db.get.return_value = MagicMock(tenant_id=ctx.tenant_id, status="draft")
    mp.setattr(invoice_draft, "_to_copy", lambda ctx, draft_id: [])
    mp.setattr(invoice_draft, "InvoiceDraft", SimpleNamespace)
    return (
        lambda ctx: invoice_draft._copy(ctx, str(uuid4()), {}),
        lambda: ctx.db.add.call_count,
    )


def _link_reseller(mp: pytest.MonkeyPatch, ctx: Any) -> Pressed:
    linked: list[object] = []
    mp.setattr(sales, "_own", lambda ctx, model, record_id: None)
    mp.setattr(sales, "partner", lambda point: lambda ctx, one: linked.append(one))
    return (
        lambda ctx: sales._link_reseller(ctx, ctx.record_id, {}),
        lambda: len(linked),
    )


def _send_stop(mp: pytest.MonkeyPatch, ctx: Any) -> Pressed:
    sent: list[object] = []
    mp.setattr(services, "send_listed_stop", lambda *a, **k: sent.append(a))
    return lambda ctx: services._send_stop(ctx, uuid4(), {}), lambda: len(sent)


def _check_connection(mp: pytest.MonkeyPatch, ctx: Any) -> Pressed:
    return lambda ctx: services._checked(ctx, uuid4(), {}), lambda: 0


#: ``list.action -> what stands in for its owner``; test_answers_are_pressed reads
#: these names as pressed.
CASES: dict[str, list[Callable[[pytest.MonkeyPatch, Any], Pressed]]] = {
    "inventory.item_category.accounts": [_group_accounts],
    "inventory.item_category.move": [_move_group],
    "inventory.item.move": [_move_item],
    "collections.chasing_case.remind": [_remind],
    "money_flows.pay_back.approve": [_approve_pay_back],
    "subscriptions.subscription.bill_on": [_bill_on],
    "subscriptions.subscription.take_over": [_take_over],
    "workforce.assignment_rule.try": [_try_rules],
    "billing.account.statement_send": [_send_statement],
    "billing.invoice_draft.copy": [_copy_draft],
    "sales.order.link_reseller": [_link_reseller],
    "services.service.send_stop": [_send_stop],
    "services.service.check_connection": [_check_connection],
}


def _press(
    ctx: Any, code: str, command: Callable[[Any], object], seal: str, answer: str
) -> object:
    works = lambda ctx, record_id, values: Worked(("Now",), ((answer,),))  # noqa: E731
    with asking(seal), calculated(ctx, code, str(ctx.record_id), {}, works):
        return command(ctx)


def _ctx() -> Any:
    record_id = uuid4()
    return SimpleNamespace(
        db=MagicMock(),
        tenant_id=uuid4(),
        actor_id="me",
        record_id=record_id,
        now=datetime(2030, 1, 1, tzinfo=UTC),
        key="press",
        can=lambda right: True,
    )


@pytest.fixture(autouse=True)
def worked_without_a_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        action_preview,
        "work_out",
        lambda ctx, works_out, record_id, values: works_out(ctx, record_id, values),
    )


@pytest.mark.parametrize(
    ("code", "stood_in"),
    [(code, one) for code, ones in CASES.items() for one in ones],
)
def test_shown_then_confirmed_is_saved_and_changed_is_shown_again(
    monkeypatch: pytest.MonkeyPatch,
    code: str,
    stood_in: Callable[[pytest.MonkeyPatch, Any], Pressed],
) -> None:
    ctx = _ctx()
    command, saved = stood_in(monkeypatch, ctx)
    with pytest.raises(PreviewAsked) as shown:
        _press(ctx, code, command, "", "as it was")
    assert saved() == 0
    seal = shown.value.preview.seal

    with pytest.raises(PreviewAsked) as again:
        _press(ctx, code, command, seal, "changed since")
    assert again.value.differs
    assert again.value.preview.worked.rows == (("changed since",),)
    assert saved() == 0

    _press(ctx, code, command, seal, "as it was")
    if stood_in not in (_try_rules, _check_connection):  # these save nothing
        assert saved() >= 1


def test_a_hand_over_that_already_stands_is_confirmed_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx()
    last = SimpleNamespace(digest="same", direction=handover.TO_ELSEWHERE)
    monkeypatch.setattr(
        handover, "take_turn", stand_in(handover.take_turn, lambda *a: None)
    )
    monkeypatch.setattr(
        handover,
        "_locked",
        stand_in(handover._locked, lambda *a: SimpleNamespace(charged_elsewhere=True)),
    )
    monkeypatch.setattr(
        handover, "digest", stand_in(handover.digest, lambda *a: "same")
    )
    monkeypatch.setattr(
        handover, "standing", stand_in(handover.standing, lambda *a: last)
    )
    said: Any = SimpleNamespace(reference="")

    def command(ctx: Any) -> object:
        return handover.say(ctx, uuid4(), said)

    with pytest.raises(PreviewAsked) as shown:
        _press(ctx, "charged_by", command, "", "as it was")
    assert (
        _press(ctx, "charged_by", command, shown.value.preview.seal, "as it was")
        is False
    )
