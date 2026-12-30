"""Payments' own records on screen: what providers said, asks to pay and
transfer slips, with their actions. Compose ``module_with_desk`` in place of
``module``.

Booking money is not Payments' to do: the side that does it hands its answers
over at ``payments.money`` (a kernel ``Partner``, since Payments may not import
it). Without it those actions refuse.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import fields
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.app_keys import outside_paused
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import (
    Ask,
    ExtensionPoint,
    Partner,
    active_contributions,
)
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Use,
    amount,
    choice,
    currency,
    day,
    existing,
    kept,
    kind,
    moment,
    none,
    reference,
    text,
)
from dotmac_kernel.doctype_resource import Paper, module_manifest, resource
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext, Worked
from dotmac_kernel.money import Money, listed_currencies
from dotmac_kernel.money import currency as currency_of
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.record_actions import GivenFile
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.record_kind import action
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_payments import accounts, models, provider, reports
from dotmac_payments.contracts import Conflict, TransferProofState
from dotmac_payments.manifest import (
    REFERENCE_RECORDS,
    SERVICE_TYPE_RECORDS,
    module,
)
from dotmac_payments.payouts import Payout, PayoutLine, paid_out_already

#: Checks on whoever saves the page: changed with the settings area's own right.
_GUARDED = frozenset(["payout_most_kept_percent"])

#: The acts a setting checks (`SettingsField.checks`); ``()``: a working choice.
_SETTING_CHECKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "payout_most_kept_percent": (("payments.payout.record",),),
    "payout_within_days": (),
    "report_open_days": (),
    "reference_ask_minutes": (),
    "reference_watch_days": (),
    "reference_payer_name": (),
    "reference_payer_email": (),
    "reference_payer_phone": (),
}

MONEY_POINT = "payments.money"
#: ``Partner`` of ``names(db, tenant_id, account_id) -> (name, number) | ()``
#: and ``invoices(db, tenant_id, ids) -> {id: number}``; who owns the accounts.
PAYER_POINT = "payments.payer_names"
AUDIT_OTHER_PAYER = "payments.slip.other_payer"
_SHOWN = Use.LIST | Use.PAGE | Use.FILE


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"payments.{code}", english)


_REFUSED = {
    "no_money": _word("refused.no_money", "Booking money is not set up here"),
    "no_provider": _word("refused.no_provider", "No payment provider is chosen"),
    "cannot_be_asked": _word(
        "refused.cannot_be_asked", "This connection cannot be asked about payments"
    ),
    "test_money": _word("refused.test_money", "Test money is not taken here"),
    "no_invoice": _word("refused.no_invoice", "No such invoice"),
    "nothing_open": _word("refused.nothing_open", "Nothing is open on this invoice"),
    "amount": _word("refused.amount", "This is not an amount of that currency"),
    "not_placeable": _word("refused.not_placeable", "Nothing here to book"),
    "same_amount": _word(
        "refused.same_amount",
        "The same amount is already on this account. Look at its payments; if "
        "this is another one, tick that it is",
    ),
    "checking": _word(
        "refused.checking",
        "We are checking an earlier payment. Nothing new is asked until we know",
    ),
    "being_paid": _word(
        "refused.being_paid", "This is already being paid. Try again in a moment"
    ),
    "under_way": _word(
        "refused.under_way",
        "A payment for one of these is under way. Try again later",
    ),
    "still_refused": _word("refused.still_refused", "It could still not be settled"),
    "no_bank": _word("refused.no_bank", "Bank statements are not set up here"),
    "which_account": _word(
        "refused.which_account",
        "First say whether this connection is the same merchant account",
    ),
    "other_account": _word(
        "refused.other_account",
        "This connection is another merchant account: nothing is taken through it",
    ),
    "no_such_payment": _word(
        "refused.no_such_payment", "No payment of this amount under that reference"
    ),
    "line_does_not_fit": _word(
        "refused.line", "The bank line is not this money, or is already matched"
    ),
}
_NO_FILE = _word("refused.no_file", "No file to open on this slip")
_NOT_NOW = _word("refused.not_now", "This is not possible now")
#: The words of `dotmac_integration.admission.PAUSED_WORDS`, for this page.
_PAUSED = _word(
    "refused.paused",
    "Work outside is paused until this database is confirmed on the server.",
)
_LINES = _word(
    "refused.payout_lines",
    "Write one payment on each line: its reference, a space and its amount",
)
_PLACES = _word(
    "refused.payout_places", "An amount has more decimals than its currency has"
)
_NOTHING_PAID = _word("refused.payout_nothing", "The sum paid is more than nothing")
_TWICE = _word("refused.payout_twice", "A payment is named twice")
_PAID_OUT = _word("refused.paid_out", "A payment is already in another payout")
_REFUSALS = (
    *_REFUSED.values(),
    _NOT_NOW,
    _PAUSED,
    _LINES,
    _PLACES,
    _NOTHING_PAID,
    _TWICE,
    _PAID_OUT,
)
#: Digits, thousands in threes if at all, a point before the decimals.
_AMOUNT = re.compile(r"(\d{1,3}(,\d{3})+|\d+)(\.(\d+))?")


def _money(run: Callable[[Any], Any]) -> Any:
    found = active_contributions(MONEY_POINT)
    if not found:
        raise ActionRefused(_REFUSED["no_money"])
    partner: Any = found[0]
    try:
        return run(partner.target)
    except Conflict:
        raise ActionRefused(_NOT_NOW) from None
    except ValueError as error:
        code = str(getattr(error, "code", "")).removeprefix("billing.")
        if code == "not_allowed":
            raise ActionForbidden("money_right") from None
        raise ActionRefused(_REFUSED.get(code, _NOT_NOW)) from None


_WHY = ActionField("why", _word("why", "Reason"), "textarea", required=True)
_INVOICE = ActionField(
    "invoice",
    _word("invoice", "Invoice"),
    "record",
    required=True,
    record="billing_invoice",
)

# --- what providers said ----------------------------------------------------
existing(
    models.ProviderReport,
    kind(
        "provider_report",
        "Provider report",
        read="payments.provider_report.read",
        change="payments.provider_report.close",
        lifecycle=none("Closed by its actions."),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="external_reference",
        no_import="Reports come from providers.",
        no_own_fields="a payment",
        ends=kept("What a provider said; it is closed with its outcome."),
    ),
    kind=text("What", 40, uses=_SHOWN | Use.FILTER),
    provider_type=text("Provider", 40, uses=_SHOWN),
    external_reference=text("Reference", 160, uses=_SHOWN | Use.SEARCH),
    other_reference=text("Also", 160, uses=_SHOWN),
    amount=amount("Amount", currency="currency_code", uses=_SHOWN),
    currency_code=currency("Currency", uses=_SHOWN),
    billing_account_id=reference(
        "Billing account", why="Billing's account.", uses=_SHOWN
    ),
    seen_at=moment("Seen", uses=_SHOWN),
    closed_at=moment("Closed", uses=_SHOWN),
    closed_by=text("Closed by", 160, uses=Use.PAGE),
    outcome=text("How it ended", 30, uses=_SHOWN),
    note=text("Reason", uses=Use.PAGE),
)

_UNPLACED = (
    "unknown_reference",
    "currency_without_account",
    "settle_failed",
)
_ASKABLE = (
    "could_not_ask",
    "never_answered",
    "not_confirmed",
    "wrong_mode",
    "not_known",
    # asked again once a person said the connection is the same account
    "another_account",
)
_REFERENCE = ActionField(
    "reference", _word("report.reference", "Reference"), "text", required=True
)


def _close(outcome: str) -> Callable[..., None]:
    def run(ctx: ListContext, report_id: UUID, values: Mapping[str, Any]) -> None:
        try:
            reports.close_provider_report(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                report_id=report_id,
                actor=str(ctx.actor_id),
                note=str(values["why"]),
                outcome=outcome,
                other_reference=str(values.get("reference") or ""),
            )
        except Conflict:
            raise ActionRefused(_NOT_NOW) from None

    return run


def _open(record: Mapping[str, Any]) -> bool:
    return not record.get("closed_at")


def _not_on_an_account(record: Mapping[str, Any]) -> bool:
    return _open(record) and not record.get("billing_account_id")


def _money_unplaced(record: Mapping[str, Any]) -> bool:
    """Money came and is on no account: never just closed."""
    return _not_on_an_account(record) and record.get("kind") in reports.ARRIVED


def _place(ctx: ListContext, report_id: UUID, values: Mapping[str, Any]) -> None:
    _money(
        lambda ledger: ledger.place(
            ctx,
            report_id,
            UUID(str(values["account"])),
            str(values["why"]),
            bool(values.get("another")),
        )
    )


def _try_again(ctx: ListContext, report_id: UUID, values: Mapping[str, Any]) -> None:
    _money(lambda ledger: ledger.try_again(ctx, report_id, str(values["why"])))


def _same(ctx: ListContext, report_id: UUID, values: Mapping[str, Any]) -> None:
    _money(
        lambda ledger: ledger.same_payment(
            ctx, report_id, str(values["reference"]).strip(), str(values["why"])
        )
    )


def _ask_again(ctx: ListContext, report_id: UUID, values: Mapping[str, Any]) -> None:
    _money(lambda ledger: ledger.ask_again(ctx, report_id, str(values["why"])))


def _not_taken(ctx: ListContext, report_id: UUID, values: Mapping[str, Any]) -> None:
    why = f"{values['why']} (said by {values['said_by']})"
    _money(lambda ledger: ledger.not_taken(ctx, report_id, why))


def _money_side(ctx: ListContext) -> bool:
    """Somebody answers ``payments.money``: without it there is nothing New
    could do."""
    return bool(active_contributions(MONEY_POINT))


def _report_action(
    code: str,
    english: str,
    run: Callable[..., None],
    applies: Callable[..., bool],
    *asked: ActionField,
    needs_module: str = "",
) -> Any:
    return action(
        code,
        _word(f"report.{code}", english),
        "payments.provider_report.close",
        run,
        ask=(*asked, _WHY),
        needs_module=needs_module,
        applies_to=applies,
        unavailable=_NOT_NOW,
        refusals=_REFUSALS,
    )


REPORT = resource(
    models.ProviderReport,
    changes=False,
    actions=(
        _report_action(
            "this_is_customer",
            "This is customer...",
            _place,
            lambda r: _not_on_an_account(r) and r.get("kind") in _UNPLACED,
            ActionField(
                "account",
                _word("report.account", "Billing account"),
                "record",
                required=True,
                record="billing_account",
            ),
            ActionField(
                "another",
                _word("report.another", "It is another payment of the same amount"),
                "checkbox",
            ),
            needs_module="money_flows",
        ),
        _report_action(
            "try_again",
            "Settle again",
            _try_again,
            lambda r: _open(r) and r.get("kind") == "settle_failed",
            needs_module="money_flows",
        ),
        _report_action(
            "ask_again",
            "Ask again",
            _ask_again,
            lambda r: _open(r) and r.get("kind") in _ASKABLE,
            needs_module="money_flows",
        ),
        # a person's evidence that the provider never took it; asked again only
        # from here on
        _report_action(
            "not_taken",
            "It was not taken",
            _not_taken,
            lambda r: _open(r) and r.get("kind") == "not_known",
            ActionField(
                "said_by",
                _word("report.said_by", "Who said so"),
                "text",
                required=True,
            ),
            needs_module="money_flows",
        ),
        _report_action(
            "same_payment",
            "Same payment",
            _same,
            _money_unplaced,
            _REFERENCE,
            needs_module="money_flows",
        ),
        _report_action(
            "sent_back",
            "Sent back",
            _close("sent_back"),
            _money_unplaced,
            _REFERENCE,
        ),
        _report_action(
            "not_ours",
            "Not ours",
            _close("not_ours"),
            lambda r: _open(r) and r.get("kind") == "not_confirmed",
        ),
        _report_action(
            "done",
            "Seen to",
            _close("done"),
            lambda r: (
                _open(r)
                and not _money_unplaced(r)
                and r.get("kind") not in reports.PRESSED
            ),
        ),
    ),
)

# --- is it the same merchant account ---------------------------------------
existing(
    models.ProviderAccount,
    kind(
        "provider_report_account",
        "Merchant account of a connection",
        read="payments.provider_report.read",
        change="payments.provider_report.close",
        lifecycle=none("Asked once; its actions answer and correct it."),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="connection_name",
        screen_only="Seen connections are kept; its actions answer them.",
        no_import="Connections are set up, not imported.",
        no_own_fields="a payment",
        ends=kept("Which account money came through; kept with the money."),
        made_by=("dotmac_payments.accounts:account_answer",),
    ),
    connection_name=text("Connection", 200, uses=_SHOWN),
    provider_type=text("Provider", 40, uses=_SHOWN | Use.FILTER),
    connection_id=reference("Connection id", why="The integrator's.", uses=Use.PAGE),
    seen_at=moment("Seen", uses=_SHOWN),
    answer=text("Same merchant account", 10, uses=_SHOWN | Use.FILTER),
    answered_at=moment("Answered", uses=_SHOWN),
    answered_by=text("Answered by", 160, uses=Use.PAGE),
)


def _answer_account(answer: str) -> Callable[..., None]:
    def run(ctx: ListContext, account_id: UUID, values: Mapping[str, Any]) -> None:
        try:
            accounts.answer_account(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                account_id=account_id,
                answer=answer,
                actor=str(ctx.actor_id),
                why=str(values["why"]),
            )
        except Conflict:
            raise ActionRefused(_NOT_NOW) from None

    return run


ACCOUNT_QUESTION = resource(
    models.ProviderAccount,
    changes=False,
    actions=tuple(
        action(
            code,
            _word(f"account.{code}", english),
            "payments.provider_report.close",
            _answer_account(answer),
            ask=(_WHY,),
            applies_to=lambda r, said=answer: r.get("answer") != said,
            unavailable=_NOT_NOW,
            refusals=_REFUSALS,
            confirm=_word(f"account.{code}_confirm", confirm),
        )
        for code, english, answer, confirm in (
            (
                "same",
                "Same merchant account",
                accounts.SAME,
                "Its money is taken and booked as this provider's.",
            ),
            (
                "another",
                "Another merchant account",
                accounts.ANOTHER,
                "No payment or payout is taken through it. What comes in is "
                "kept on the provider reports.",
            ),
        )
    ),
)

# --- asks to pay -------------------------------------------------------------
existing(
    models.PaymentAsk,
    kind(
        "payment_ask",
        "Payment ask",
        read="payments.ask.read",
        change="payments.ask.create",
        lifecycle=none("An ask has no steps."),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="reference",
        no_import="Asks are made one by one.",
        no_own_fields="a payment",
        ends=kept("An ask that was sent to the payer."),
    ),
    # shown only through `_pages`, so that one place answers it
    private=("checkout_url",),
    forms=True,
    reference=text("Reference", 120, uses=_SHOWN | Use.SEARCH),
    invoice_id=reference("Invoice", why="Billing's invoice.", uses=Use.PAGE),
    payer_contact=text("Payer's e-mail", 254, uses=_SHOWN | Use.CREATE),
    asked_at=moment("Asked", uses=_SHOWN),
)


def shown_pages(db: Any, tenant_id: UUID, ids: Any) -> dict[Any, str]:
    """The stored page to pay on of each ask: the one place a list, a record and
    a file read it. None is given while outside work waits (D-1558)."""
    if outside_paused(db):
        return {}
    ask = models.PaymentAsk
    return {
        row.id: row.checkout_url
        for row in db.scalars(
            select(ask).where(ask.tenant_id == tenant_id, ask.id.in_(ids))
        )
        if row.checkout_url
    }


def _pages(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    return shown_pages(db, scope.tenant_id, ids)


def _ask(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    contact = str(values["payer_contact"]).strip()
    invoice_id = UUID(str(values["invoice"]))
    if outside_paused(ctx.db):
        raise ActionRefused(_PAUSED)
    said, delivery = _money(lambda ledger: ledger.ask(ctx, invoice_id, contact))
    ctx.db.add(
        models.PaymentAsk(
            id=record_id,
            tenant_id=ctx.tenant_id,
            reference=said,
            invoice_id=invoice_id,
            payer_contact=contact,
            delivery_id=delivery,
            asked_at=datetime.now(UTC),
        )
    )
    ctx.db.flush()
    return record_id


def _get_link(ctx: ListContext, ask_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.scalar(
        select(models.PaymentAsk).where(
            models.PaymentAsk.tenant_id == ctx.tenant_id,
            models.PaymentAsk.id == ask_id,
        )
    )
    if row is None:
        raise ActionRefused(_NOT_NOW)
    if outside_paused(ctx.db):
        raise ActionRefused(_PAUSED)
    url = _money(
        lambda ledger: ledger.checkout_url(ctx.db, ctx.tenant_id, row.delivery_id)
    )
    if not url:
        raise ActionRefused(_NOT_NOW)
    row.checkout_url = url
    ctx.db.flush()


ASK = resource(
    models.PaymentAsk,
    create=_ask,
    creates_when=_money_side,
    changes=False,
    ask=(_INVOICE,),
    refusals=_REFUSALS,
    computed=(computed("pay_page", "Page to pay on", _pages),),
    actions=(
        action(
            "get_link",
            _word("ask.link", "Get the page to pay on"),
            "payments.ask.create",
            _get_link,
            needs_module="money_flows",
            confirm=_word("ask.link_confirm", "Get the page to pay on?"),
            applies_to=lambda r: not r.get("pay_page", r.get("checkout_url")),
            unavailable=_NOT_NOW,
            refusals=_REFUSALS,
        ),
    ),
)

# --- transfer slips ----------------------------------------------------------
existing(
    models.PaymentTransferProof,
    kind(
        "transfer_slip",
        "Transfer slip",
        read="payments.slip.read",
        change="payments.slip.submit",
        lifecycle=none("Approved against the bank line, or rejected."),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="submitted_reference",
        no_import="Slips are given one by one.",
        no_own_fields="a payment",
        ends=kept("The payer's proof; it is approved or rejected."),
    ),
    forms=True,
    submitted_reference=text("Bank reference", 120, uses=_SHOWN | Use.CREATE),
    document_reference=text("Slip", 160, uses=Use.CREATE),
    currency_code=currency("Currency", uses=_SHOWN),
    declared_amount=amount("Amount", currency="currency_code", uses=_SHOWN),
    declared_at=moment("Sent", uses=_SHOWN | Use.SORT),
    sent_on=day("Paid on, as said", uses=_SHOWN),
    sent_from=text("Paid from which bank, as said", 100, uses=_SHOWN),
    state=choice("State", TransferProofState, uses=_SHOWN | Use.FILTER),
)


def _payer_names() -> Any:
    found = active_contributions(PAYER_POINT)
    if not found:
        return None
    partner: Any = found[0]
    return partner.target


def _what_for(db: Any, tenant_id: UUID, ids: Any) -> dict[UUID, tuple[str, list[UUID]]]:
    """``{slip id: (payer, invoices it is for)}``."""
    proof, intent = models.PaymentTransferProof, models.PaymentIntent
    rows = db.execute(
        select(proof.id, intent.payer_reference, intent.target_reference)
        .join(
            intent,
            (intent.tenant_id == proof.tenant_id) & (intent.id == proof.intent_id),
        )
        .where(proof.tenant_id == tenant_id, proof.id.in_(ids))
    ).all()
    found: dict[UUID, tuple[str, list[UUID]]] = {}
    for proof_id, payer, target in rows:
        kind_, _, value = str(target).partition(":")
        if kind_ == "invoice":
            chosen = [UUID(value)]
        else:
            chosen = list(
                db.scalars(
                    select(models.PaymentChoice.document_id).where(
                        models.PaymentChoice.tenant_id == tenant_id,
                        models.PaymentChoice.target_reference == target,
                    )
                )
            )
        found[proof_id] = (str(payer), chosen)
    return found


def _names_of(db: Any, tenant_id: UUID, payer: str) -> tuple[str, ...]:
    partner = _payer_names()
    kind_, _, value = payer.partition(":")
    if partner is None or kind_ != "account":
        return ()
    return tuple(partner.names(db, tenant_id, UUID(value)))


def _slip_from(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    return {
        proof_id: ", ".join(_names_of(db, scope.tenant_id, payer))
        for proof_id, (payer, _) in _what_for(db, scope.tenant_id, ids).items()
    }


def _slip_invoices(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    partner = _payer_names()
    said: dict[Any, str] = {}
    for proof_id, (_, chosen) in _what_for(db, scope.tenant_id, ids).items():
        if not chosen:
            said[proof_id] = "Money added to the account"
            continue
        numbers = (
            {} if partner is None else partner.invoices(db, scope.tenant_id, chosen)
        )
        said[proof_id] = ", ".join(str(numbers.get(one, one)) for one in chosen)
    return said


def _slip_places(db: Any, tenant_id: UUID, proof_id: UUID) -> list[tuple[str, UUID]]:
    """The records the payer could have added the proof to."""
    payer, chosen = _what_for(db, tenant_id, [proof_id])[proof_id]
    places = [("billing.billing_invoice", one) for one in chosen]
    if payer.startswith("account:"):
        places.append(("billing.billing_account", UUID(payer.partition(":")[2])))
    return places


def _file_of(proof: Any) -> UUID | None:
    try:
        return UUID(proof.document_reference)
    except ValueError:
        return None  # typed by staff: the text is all there is


def _slip_names(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """The name of each slip's file, or what staff typed."""
    road = record_files_road()
    proof = models.PaymentTransferProof
    said: dict[Any, str] = {}
    for row in db.scalars(
        select(proof).where(proof.tenant_id == scope.tenant_id, proof.id.in_(ids))
    ):
        file_id = _file_of(row)
        if file_id is None:
            said[row.id] = row.document_reference
            continue
        if road is None or road.checked_name is None:
            continue
        for record_type, holder in _slip_places(db, scope.tenant_id, row.id):
            if name := road.checked_name(
                db, scope.tenant_id, record_type, holder, file_id
            ):
                said[row.id] = name
                break
    return said


def _slip_file(ctx: ListContext, proof_id: UUID) -> GivenFile:
    """The file sent as proof, only while the slip waits to be confirmed: the
    right to confirm it opens it, with no right over the record it hangs on."""
    road = record_files_road()
    proof = ctx.db.get(models.PaymentTransferProof, proof_id)
    if (
        road is None
        or road.checked_read is None
        or proof is None
        or proof.tenant_id != ctx.tenant_id
        or proof.state != TransferProofState.SUBMITTED
        or (file_id := _file_of(proof)) is None
    ):
        raise ActionRefused(_NO_FILE)
    for record_type, holder in _slip_places(ctx.db, ctx.tenant_id, proof_id):
        found = road.checked_read(ctx.db, ctx.tenant_id, record_type, holder, file_id)
        if found is not None:
            return GivenFile(*found)
    raise ActionRefused(_NO_FILE)


def _submit(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    proof: UUID = _money(
        lambda ledger: ledger.submit_slip(
            ctx,
            UUID(str(values["invoice"])),
            Decimal(str(values["amount"])),
            str(values["submitted_reference"]).strip(),
            str(values["document_reference"]).strip(),
        )
    )
    return proof


def _approve(ctx: ListContext, proof_id: UUID, values: Mapping[str, Any]) -> None:
    proof = ctx.db.get(models.PaymentTransferProof, proof_id)
    if proof is None or proof.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NOT_NOW)
    payer, _ = _what_for(ctx.db, ctx.tenant_id, [proof_id])[proof_id]
    why = str(values.get("why") or "").strip()
    _money(
        lambda ledger: ledger.approve_slip(
            ctx,
            proof_id,
            UUID(str(values["line"])),
            why=why,
            bank_reference=proof.submitted_reference,
            names=_names_of(ctx.db, ctx.tenant_id, payer),
        )
    )
    if why:
        write_audit_event(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_type="user",
            actor_id=str(ctx.actor_id),
            action=AUDIT_OTHER_PAYER,
            entity_type="transfer_slip",
            entity_id=str(proof_id),
            details={"why": why[:500]},
        )


def _approve_works(
    ctx: ListContext, proof_id: str, values: Mapping[str, Any]
) -> Worked:
    proof = ctx.db.get(models.PaymentTransferProof, UUID(str(proof_id)))
    if proof is None or proof.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NOT_NOW)
    payer, _ = _what_for(ctx.db, ctx.tenant_id, [proof.id])[proof.id]
    found: Worked = _money(
        lambda ledger: ledger.slip_line(
            ctx,
            UUID(str(values["line"])),
            bank_reference=proof.submitted_reference,
            names=_names_of(ctx.db, ctx.tenant_id, payer),
            slip_amount=Money.of(
                proof.declared_amount, currency_of(proof.currency_code)
            ),
        )
    )
    return found


def _reject(ctx: ListContext, proof_id: UUID, values: Mapping[str, Any]) -> None:
    try:
        provider.reject_slip(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            proof_id=proof_id,
            reviewer=str(ctx.actor_id),
            reason=str(values["why"]),
        )
    except Conflict:
        raise ActionRefused(_NOT_NOW) from None


def _submitted(record: Mapping[str, Any]) -> bool:
    return str(record.get("state")) == TransferProofState.SUBMITTED.value


SLIP = resource(
    models.PaymentTransferProof,
    create=_submit,
    creates_when=_money_side,
    changes=False,
    ask=(
        _INVOICE,
        ActionField(
            "amount",
            _word("slip.amount", "Amount sent"),
            required=True,
            value_type="decimal",
            decimals=2,
        ),
    ),
    # choosing the bank line reads statement lines under their own rule
    asks_rights=rights_where_installed("banking.bank_payment.all_private"),
    refusals=_REFUSALS,
    computed=(
        computed("payer", "From", _slip_from),
        computed("for_invoices", "For", _slip_invoices),
        computed("slip_file", "Slip file", _slip_names),
    ),
    papers=(
        Paper(
            "open_file",
            _word("slip.open_file", "Open the file"),
            "payments.slip.approve",
            _slip_file,
            applies_to=_submitted,
        ),
    ),
    actions=(
        action(
            "approve",
            _word("slip.approve", "Approve against the bank line"),
            "payments.slip.approve",
            _approve,
            needs_module="money_flows",
            ask=(
                ActionField(
                    "line",
                    _word("slip.line", "Bank statement line"),
                    "record",
                    required=True,
                    record="bank_statement_line",
                ),
                ActionField(
                    "why",
                    _word("slip.why_theirs", "Why this line is their money"),
                    "textarea",
                ),
            ),
            applies_to=_submitted,
            unavailable=_NOT_NOW,
            refusals=_REFUSALS,
            works_out=_approve_works,
        ),
        action(
            "reject",
            _word("slip.reject", "Reject"),
            "payments.slip.approve",
            _reject,
            ask=(_WHY,),
            applies_to=_submitted,
            unavailable=_NOT_NOW,
            refusals=_REFUSALS,
            tone="negative",
            confirm=_word("slip.reject_confirm", "Reject this slip?"),
        ),
    ),
)

# --- what providers paid out -----------------------------------------------
existing(
    models.ProviderPayout,
    kind(
        "payout",
        "Payout",
        read="payments.payout.read",
        change="payments.payout.record",
        lifecycle=none("Recorded once; never changed, only taken back."),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="payout_reference",
        no_import="A payout is recorded with the payments in it.",
        no_own_fields="a payment",
        ends=kept("A payout is taken back with a reason; it stays."),
    ),
    provider_type=text("Provider", 40, uses=_SHOWN | Use.FILTER),
    payout_reference=text("Reference", 160, uses=_SHOWN | Use.SEARCH),
    net_amount=amount("Paid out", currency="currency_code", uses=_SHOWN),
    currency_code=currency("Currency", uses=_SHOWN),
    paid_on=day("Paid on", uses=_SHOWN | Use.SORT),
    recorded_at=moment("Recorded", uses=_SHOWN),
    withdrawn_at=moment("Taken back", uses=_SHOWN),
    withdrawn_why=text("Why taken back", 400, uses=_SHOWN),
    taken_off=amount("Taken off for refunds", currency="currency_code", uses=Use.PAGE),
    not_booked_why=text("Why not in the books", 400, uses=_SHOWN),
    private=("withdrawn_by",),
)


def payout_lines(said: str, places: int) -> tuple[PayoutLine, ...]:
    """One payment on each line: its reference, then its amount, with no more
    decimals than the currency has."""
    found: list[PayoutLine] = []
    for row in said.splitlines():
        if not row.strip():
            continue
        parts = row.split()
        written = _AMOUNT.fullmatch(parts[-1])
        if len(parts) != 2 or written is None:
            raise ActionRefused(_LINES)
        if len(written[4] or "") > places:
            raise ActionRefused(_PLACES)
        gross = Decimal(parts[-1].replace(",", ""))
        if gross <= 0:
            raise ActionRefused(_LINES)
        if any(line.external_reference == parts[0] for line in found):
            raise ActionRefused(_TWICE)
        found.append(PayoutLine(parts[0], gross))
    if not found:
        raise ActionRefused(_LINES)
    return tuple(found)


def _providers(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    """Those that have confirmed a payment here."""
    held = ctx.db.scalars(
        select(models.PaymentConfirmation.provider_type)
        .where(models.PaymentConfirmation.tenant_id == ctx.tenant_id)
        .distinct()
    )
    return tuple((code, code.title()) for code in sorted(held))


def _currencies(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    return tuple((unit.code, unit.code) for unit in listed_currencies())


def _record_payout(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
    paid_on = values["day"]
    places = currency_of(str(values["currency"])).minor_units
    net = Decimal(str(values["net"]))
    if not net.is_finite() or net <= 0:
        raise ActionRefused(_NOTHING_PAID)
    if net != net.quantize(Decimal(1).scaleb(-places)):
        raise ActionRefused(_PLACES)
    taken_off = Decimal(str(values.get("netted") or "0"))
    if (
        not taken_off.is_finite()
        or taken_off < 0
        or taken_off != taken_off.quantize(Decimal(1).scaleb(-places))
    ):
        raise ActionRefused(_PLACES)
    payout = Payout(
        taken_off=taken_off,
        provider_type=str(values["provider"]),
        payout_reference=str(values["reference"]).strip(),
        currency=str(values["currency"]),
        net=net,
        paid_on=(
            paid_on if isinstance(paid_on, date) else date.fromisoformat(str(paid_on))
        ),
        lines=payout_lines(str(values["lines"]), places),
    )
    scope = TenantScope(ctx.tenant_id)
    if paid_out_already(ctx.db, scope=scope, payout=payout) is not None:
        raise ActionRefused(_PAID_OUT)
    account = values.get("bank_account")
    return _money(
        lambda ledger: ledger.record_payout(
            ctx, payout, UUID(str(account)) if account else None
        )
    )


def _book_payout(ctx: ListContext, payout_id: UUID, values: Mapping[str, Any]) -> None:
    account = values.get("bank_account")
    _money(
        lambda ledger: ledger.book_payout(
            ctx, payout_id, UUID(str(account)) if account else None
        )
    )


def _take_back_payout(
    ctx: ListContext, payout_id: UUID, values: Mapping[str, Any]
) -> None:
    why = str(values.get("why") or "").strip()
    if not why:
        raise ActionRefused(_NOT_NOW)
    _money(lambda ledger: ledger.withdraw_payout(ctx, payout_id, why))


def _standing_payout(record: Mapping[str, Any]) -> bool:
    return record.get("withdrawn_at") is None


PAYOUT = resource(
    models.ProviderPayout,
    changes=False,
    # billing's own commands ask these in the same save; the three actions
    # that book or take back are there only with money flows
    asks_rights=rights_where_installed("billing.payout.book", "billing.payout.unbook"),
    actions=(
        action(
            "record",
            _word("payout.record", "Record a payout"),
            "payments.payout.record",
            _record_payout,
            on="list",
            needs_module="money_flows",
            ask=(
                ActionField(
                    "provider",
                    _word("payout.provider", "Provider"),
                    "select",
                    required=True,
                    options=_providers,
                ),
                ActionField(
                    "reference",
                    _word("payout.reference", "Payout reference"),
                    required=True,
                    max_length=160,
                ),
                ActionField(
                    "currency",
                    _word("payout.currency", "Currency"),
                    "select",
                    required=True,
                    options=_currencies,
                ),
                ActionField(
                    "net",
                    _word("payout.net", "Sum paid to the bank"),
                    required=True,
                    value_type="decimal",
                    decimals=3,
                ),
                ActionField(
                    "day",
                    _word("payout.paid_on", "Paid on"),
                    "date",
                    required=True,
                    value_type="date",
                ),
                ActionField(
                    "lines",
                    _word("payout.lines", "Payments in it: reference and amount"),
                    "textarea",
                    required=True,
                ),
                ActionField(
                    "netted",
                    _word("payout.taken_off", "Taken off for refunds"),
                    value_type="decimal",
                    decimals=3,
                ),
                ActionField(
                    "bank_account",
                    _word("payout.bank_account", "Bank account"),
                    "record",
                    record="bank_account",
                ),
            ),
            refusals=_REFUSALS,
        ),
        action(
            "book",
            _word("payout.book", "Book it"),
            "billing.payout.book",
            _book_payout,
            needs_module="money_flows",
            ask=(
                ActionField(
                    "bank_account",
                    _word("payout.bank_account", "Bank account"),
                    "record",
                    record="bank_account",
                ),
            ),
            applies_to=_standing_payout,
            unavailable=_NOT_NOW,
            refusals=_REFUSALS,
        ),
        action(
            "take_back",
            _word("payout.take_back", "Take back"),
            "payments.payout.record",
            _take_back_payout,
            needs_module="money_flows",
            ask=(_WHY,),
            applies_to=_standing_payout,
            unavailable=_NOT_NOW,
            refusals=_REFUSALS,
            tone="negative",
            confirm=_word("payout.take_back_confirm", "Take back this payout?"),
        ),
    ),
)

_SETTINGS = "payments.settings.manage"
_RIGHTS = (
    ("payments.provider_report.read", "See what providers said."),
    ("payments.ask.read", "See asks to pay."),
    ("payments.ask.create", "Ask a payer to pay."),
    ("payments.slip.read", "See transfer slips."),
    ("payments.slip.submit", "Enter a transfer slip."),
    ("payments.slip.approve", "Approve or reject a transfer slip."),
    (_SETTINGS, "Change the settings of payments."),
)

module_with_desk = module_manifest(
    # the pages of one module are made from all its records at once
    REFERENCE_RECORDS,
    SERVICE_TYPE_RECORDS,
    REPORT,
    ACCOUNT_QUESTION,
    ASK,
    SLIP,
    PAYOUT,
    **{
        **{f.name: getattr(module, f.name) for f in fields(module) if f.init},
        "web_surfaces": (),
        # nobody holds these until given them
        "permissions": (
            *module.permissions,
            *(
                PermissionSpec(code, said, held_by_nobody=True)
                for code, said in _RIGHTS
            ),
        ),
        # their pickers, where those modules are
        "works_with": (*module.works_with, "billing", "banking", "money_flows"),
        "audit_actions": (*module.audit_actions, AUDIT_OTHER_PAYER),
        "extension_points": (
            *module.extension_points,
            ExtensionPoint(MONEY_POINT, Partner),
            ExtensionPoint(
                PAYER_POINT,
                Partner,
                asks=(
                    Ask("names", when="save"),
                    Ask("invoices", when="save"),
                ),
            ),
        ),
        "settings_exempt": (),
        # the page's group, declared here too: billing need not be installed
        "settings_groups": (
            *module.settings_groups,
            SettingsGroup("billing", _word("settings.group", "Billing"), order=58),
        ),
        "settings_pages": (
            SettingsPageSpec(
                code="payments.money",
                title=_word("settings.title", "Payments"),
                group="billing",
                fields=(
                    *(
                        SettingsField(
                            "payments",
                            key,
                            "number",
                            section="money",
                            checks=_SETTING_CHECKS.get(key),
                            guards=key in _GUARDED,
                        )
                        for key in (
                            "payout_within_days",
                            "payout_most_kept_percent",
                            "report_open_days",
                            "reference_ask_minutes",
                            "reference_watch_days",
                        )
                    ),
                    *(
                        SettingsField(
                            "payments",
                            key,
                            "text",
                            section="money",
                            checks=_SETTING_CHECKS.get(key),
                        )
                        for key in (
                            "reference_payer_name",
                            "reference_payer_email",
                            "reference_payer_phone",
                        )
                    ),
                    SettingsField(
                        "payments",
                        "month_unbooked_reference",
                        "choice",
                        section="money",
                        checks=(("accounting.period.close",),),
                        guards=True,
                    ),
                ),
                sections=(
                    SettingsSection("money", _word("settings.section", "Payments")),
                ),
                read=_SETTINGS,
                manage=_SETTINGS,
            ),
        ),
    },
)

__all__ = ["MONEY_POINT", "module_with_desk"]
