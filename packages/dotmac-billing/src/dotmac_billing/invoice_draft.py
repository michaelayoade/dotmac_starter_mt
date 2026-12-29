"""The invoice somebody types: a draft until it is issued.

A draft is a record of its own. It owes nothing, has no number and nothing
books from it. Its amounts are never typed or kept: they are worked out from
quantity, price, discount and the tax of each line, shown, and worked out again
when the invoice is issued (`by_hand`).

The pages (`account_pages`) declare the
billing account a draft is made for.
"""

from __future__ import annotations

import enum
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final, Protocol
from uuid import UUID, uuid4

from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.audit_record import acting
from dotmac_kernel.contributions import (
    ContributionError,
    Partner,
    active_contributions,
)
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    Use,
    action,
    choice,
    currency,
    day,
    flag,
    kept,
    kind,
    lets_go,
    link,
    must,
    none,
    removed_only,
    steps,
    text,
    whole,
)
from dotmac_kernel.doctype import quantity as exact  # a line has a "quantity"
from dotmac_kernel.doctype_resource import resource, send
from dotmac_kernel.lists import (
    ActionRefused,
    FieldErrors,
    ListContext,
    SaidRefusal,
    Worked,
)
from dotmac_kernel.money import Money
from dotmac_kernel.needs import together
from dotmac_kernel.record_actions import Step, actions_of, carried_by
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import UniqueConstraint, select
from sqlalchemy.orm import Mapped

from dotmac_billing import (
    account_kind,  # noqa: F401  (billing_account)
    approval,
    invoice_page,  # noqa: F401  (billing_invoice)
    models,
    service,
)
from dotmac_billing.asset_sales import sells_assets, sold_elsewhere
from dotmac_billing.declared import (
    DRAFT_BY_DOCUMENT_POINT,
    DRAFT_TABLES,
    LINE_TAX_POINT,
)
from dotmac_billing.declared import core as module
from dotmac_billing.documents import (
    EXEMPT,
    VAT_UNANSWERED,
    DocumentsRefused,
    untaxed,
)
from dotmac_billing.models import SCHEMA

#: The one tax category that needs no partner: it carries no tax.


class LineTax(Protocol):
    def quote(
        self,
        db: Any,
        tenant_id: UUID,
        *,
        billing_account_id: UUID,
        category: str,
        amount: Money,
        price_includes_tax: bool,
        day: date,
    ) -> tuple[Money, Money, Money]:
        """(without tax, tax, with tax); refuses with `BillingRuleViolation`."""
        ...

    def determine(
        self,
        db: Any,
        tenant_id: UUID,
        *,
        billing_account_id: UUID,
        category: str,
        amount: Money,
        price_includes_tax: bool,
        day: date,
        source_ref: str,
        at: datetime,
        expect_withheld: bool,
    ) -> tuple[Money, Money, Money, tuple[Any, ...], tuple[Any, ...]]:
        """The figures of ``quote`` with the evidence an invoice keeps."""
        ...


class DraftStatus(enum.StrEnum):
    DRAFT = "draft"
    ISSUED = "issued"
    #: Given up: nothing stands on it any more.
    WITHDRAWN = "withdrawn"


class LineFor(enum.StrEnum):
    SERVICE = "service"
    INSTALLATION = "installation"
    EQUIPMENT = "equipment"
    OTHER = "other"
    #: A sold asset: the account the asset module names, not revenue.
    ASSET_SALE = "asset_sale"


def _offered(value: str) -> bool:
    return value != LineFor.ASSET_SALE.value or sells_assets()


def _offered_for(db: Any, tenant_id: Any, value: str) -> bool:
    return _offered(value) or sold_elsewhere(db, tenant_id)


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"billing.invoice_draft.{code}", english)


NOT_EXACT: Final = _word(
    "not_exact", "Quantity times price is not exact in this currency"
)
DISCOUNT_TOO_MUCH: Final = _word(
    "discount_too_much", "The discount is more than the line, or not exact"
)
NOT_POSITIVE: Final = _word("not_positive", "The quantity is more than zero")
NEGATIVE: Final = _word(
    "negative_price", "A price is never below zero: a deduction is a discount"
)
NO_TAX: Final = _word("no_tax", VAT_UNANSWERED)
TAX_REFUSED: Final = _word("tax_refused", "No tax is set for this category and date")
_PERIOD_HALF: Final = "Give both days of the period, or neither"
PERIOD_HALF: Final = _word("period_half", _PERIOD_HALF)
PERIOD_ORDER: Final = _word("period_order", "The period ends before it starts")
ACCOUNT_FIXED: Final = _word(
    "account_fixed", "The billing account of a draft is not changed"
)
DUE_BEFORE: Final = _word("due_before", "The due date is before the invoice date")
NO_SALE_ACCOUNT: Final = _word("no_sale_account", "No account is set for asset sales")
WORDS: Final = (
    NOT_EXACT,
    DISCOUNT_TOO_MUCH,
    NOT_POSITIVE,
    NEGATIVE,
    NO_TAX,
    TAX_REFUSED,
    PERIOD_HALF,
    PERIOD_ORDER,
    ACCOUNT_FIXED,
    DUE_BEFORE,
    NO_SALE_ACCOUNT,
)


_LINE: Final = Use.LIST | Use.PAGE | Use.FORM | Use.FILE


def _works(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Any:
    from dotmac_billing.invoice_draft_issue import works

    return works(ctx, record_id, values)


class InvoiceDraft(Record):
    """An invoice somebody is writing. Not a claim on anybody."""

    __tablename__ = "invoice_drafts"
    __kind__ = kind(
        "invoice_draft",
        "Invoice draft",
        read="billing.invoice_draft.read",
        change="billing.invoice.draft",
        lifecycle=steps(
            "status",
            start="draft",
            actions=(
                action(
                    "issue",
                    "Issue",
                    right="billing.invoice.issue",
                    from_states=("draft",),
                    to="issued",
                    works_out=_works,
                    undone_by="An invoice never becomes a draft again; it is "
                    "voided or credited.",
                ),
                # nothing is booked: what stood on it is free again (`live_lines`)
                lets_go(
                    action(
                        "withdraw",
                        "Withdraw",
                        right="billing.invoice.draft",
                        from_states=("draft",),
                        to="withdrawn",
                        reason=True,
                        undone_by="A withdrawn draft stays withdrawn; type a new one.",
                    )
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="note",
        ends=kept("A draft is issued or withdrawn; it stays."),
        # issuing refuses an empty draft itself
        must=(must("lines:invoice_draft_line", at="issue", checked_in_code=True),),
        no_export="a draft is not a record of account",
        no_import="a draft is typed",
        no_own_fields="what an invoice says is fixed by its parts",
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "invoice_id", name="uq_invoice_drafts_invoice"),
        {"schema": SCHEMA},
    )

    billing_account_id: Mapped[UUID] = link(
        "billing_account", "Billing account", uses=_LINE | Use.FILTER
    )
    #: The account's, set when the draft is made.
    currency_code: Mapped[str] = currency("Currency", uses=Use.LIST | Use.PAGE)
    #: Empty: the day it is issued.
    invoice_date: Mapped[date | None] = day("Invoice date", uses=_LINE)
    #: Postpaid only. Empty: the invoice date and the account's payment days.
    due_date: Mapped[date | None] = day("Due date", uses=Use.PAGE | Use.FORM)
    #: Empty: the company's invoice numbers.
    series_code: Mapped[str | None] = text(
        "Number series", 80, uses=Use.PAGE | Use.FORM
    )
    note: Mapped[str | None] = text("Note", 500, uses=_LINE | Use.SEARCH)
    status: Mapped[DraftStatus] = choice(
        "Status",
        DraftStatus,
        default=DraftStatus.DRAFT,
        uses=Use.LIST | Use.PAGE | Use.FILTER,
    )
    #: The invoice the draft became, for good.
    invoice_id: Mapped[UUID | None] = link("billing_invoice", "Invoice", uses=Use.PAGE)


class InvoiceDraftLine(Record):
    __tablename__ = "invoice_draft_lines"
    __kind__ = kind(
        "invoice_draft_line",
        "Invoice draft line",
        read="billing.invoice_draft.read",
        change="billing.invoice.draft",
        lifecycle=none("its draft's"),
        ends=removed_only("on its draft's form, while the draft is not issued"),
        sees=THROUGH_PARENT,
        parent="draft_id",
        numbered=True,
        line="line_number",
        # a period is both days or neither
        must=(together("period_from", "period_to", says=_PERIOD_HALF),),
        title="description",
        no_export="a draft is not a record of account",
        no_import="a draft is typed",
        no_own_fields="what an invoice says is fixed by its parts",
    )
    __table_args__ = ({"schema": SCHEMA},)

    draft_id: Mapped[UUID] = link("invoice_draft", "Draft", uses=_LINE)
    line_number: Mapped[int] = whole("Line", uses=Use.LIST | Use.PAGE)
    what_for: Mapped[LineFor] = choice(
        "What for",
        LineFor,
        default=LineFor.SERVICE,
        uses=_LINE,
        offered_for=_offered_for,
    )
    description: Mapped[str] = text("Description", 500, uses=_LINE)
    period_from: Mapped[date | None] = day("Period from", uses=_LINE)
    period_to: Mapped[date | None] = day("Period until", uses=_LINE)
    quantity: Mapped[Decimal] = exact("Quantity", uses=_LINE)
    price: Mapped[Decimal] = exact("Price", uses=_LINE)
    price_includes_tax: Mapped[bool] = flag(
        "Price includes VAT", False, uses=Use.PAGE | Use.FORM
    )
    tax_category: Mapped[str] = text("Tax category", 80, uses=_LINE)
    discount: Mapped[Decimal | None] = exact("Discount", uses=_LINE)
    #: Set where another module's action made the line (recorded time, a
    #: device's charge): that record is billed once, so no copy takes it.
    made_from_record: Mapped[bool] = flag(
        "Made from another record", False, uses=Use.PAGE
    )


# ── Amounts ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Priced:
    """A line before tax: what is taxed, and the discount taken off it."""

    amount: Decimal
    discount: Decimal


def _exact(value: Decimal, minor_units: int) -> bool:
    return value == value.quantize(Decimal(1).scaleb(-minor_units))


def priced(
    count: Decimal, price: Decimal, discount: Decimal | None, minor_units: int
) -> Priced:
    """Quantity times price, less the discount. Nothing is rounded here: a line
    that would need rounding is refused."""
    off = discount or Decimal(0)
    if count <= 0:
        raise ActionRefused(NOT_POSITIVE)
    if price < 0:
        raise ActionRefused(NEGATIVE)
    gross = count * price
    if not _exact(gross, minor_units):
        raise ActionRefused(NOT_EXACT)
    if off < 0 or off > gross or not _exact(off, minor_units):
        raise ActionRefused(DISCOUNT_TOO_MUCH)
    return Priced(gross - off, off)


def tax_partner() -> LineTax | None:
    try:
        found = active_contributions(LINE_TAX_POINT)
    except ContributionError:
        return None
    for entry in found:
        target = getattr(entry, "target", None)
        if target is not None:
            return target
    return None


def money_of(amount: Decimal, account: Any) -> Money:
    return service._money(amount, account.currency, account.minor_units)


def taxed(
    db: Any, tenant_id: UUID, account: Any, line: Any, on: date
) -> tuple[Money, Money, Money]:
    """(without VAT, VAT, total) of one line as an invoice of ``on`` would say."""
    found = priced(line.quantity, line.price, line.discount, account.minor_units)
    amount = money_of(found.amount, account)
    partner = tax_partner()
    if partner is None:
        try:
            untaxed(db, tenant_id)
        except DocumentsRefused:
            raise ActionRefused(NO_TAX) from None
        return amount, money_of(Decimal(0), account), amount
    try:
        return partner.quote(
            db,
            tenant_id,
            billing_account_id=account.id,
            category=line.tax_category,
            amount=amount,
            price_includes_tax=line.price_includes_tax,
            day=on,
        )
    except service.BillingRuleViolation as error:
        raise ActionRefused(TAX_REFUSED) from error


def account_of(db: Any, tenant_id: UUID, account_id: UUID) -> Any:
    account = models.BillingAccount
    return db.scalar(
        select(account).where(account.tenant_id == tenant_id, account.id == account_id)
    )


def lines_of(db: Any, tenant_id: UUID, draft_id: UUID) -> Sequence[InvoiceDraftLine]:
    line = InvoiceDraftLine
    return db.scalars(
        select(line)
        .where(line.tenant_id == tenant_id, line.draft_id == draft_id)
        .order_by(line.line_number)
    ).all()


def live_lines(db: Any, tenant_id: UUID, line_ids: set[UUID]) -> set[UUID]:
    """Of these draft lines, those that still hold what they were made from:
    there, and their draft not withdrawn."""
    line, draft = InvoiceDraftLine, InvoiceDraft
    return set(
        db.scalars(
            select(line.id)
            .join(
                draft,
                (draft.tenant_id == line.tenant_id) & (draft.id == line.draft_id),
            )
            .where(
                line.tenant_id == tenant_id,
                line.id.in_(line_ids),
                draft.status != DraftStatus.WITHDRAWN,
            )
        )
    )


def _figures(position: int) -> Any:
    """Without VAT (0), VAT (1) or total (2) of each line on a page."""

    def read(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
        line, draft = InvoiceDraftLine, InvoiceDraft
        rows = db.execute(
            select(line, draft)
            .join(
                draft,
                (draft.tenant_id == line.tenant_id) & (draft.id == line.draft_id),
            )
            .where(line.tenant_id == scope.tenant_id, line.id.in_(list(ids)))
        ).all()
        out: dict[Any, str] = {}
        for row, above in rows:
            account = account_of(db, scope.tenant_id, above.billing_account_id)
            on = above.invoice_date or company_day(
                db, scope.tenant_id, above.created_at
            )
            try:
                out[row.id] = str(
                    taxed(db, scope.tenant_id, account, row, on)[position].amount
                )
            except ActionRefused:
                out[row.id] = "—"
        return out

    return read


def _refuse_dates(values: Mapping[str, Any], held: Any = None) -> None:
    def said(name: str) -> Any:
        return values[name] if name in values else getattr(held, name, None)

    issued, due = said("invoice_date"), said("due_date")
    if issued and due and due < issued:
        raise FieldErrors({"due_date": DUE_BEFORE})


def _new(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _refuse_dates(values)
    account = account_of(ctx.db, ctx.tenant_id, values["billing_account_id"])
    ctx.db.add(
        InvoiceDraft(
            id=record_id,
            tenant_id=ctx.tenant_id,
            status=DraftStatus.DRAFT,
            currency_code=account.currency,
            **values,
        )
    )


def _edit(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(InvoiceDraft, record_id)
    held = row.billing_account_id
    if values.get("billing_account_id", held) != held:
        raise FieldErrors({"billing_account_id": ACCOUNT_FIXED})
    _refuse_dates(values, row)
    for name, value in values.items():
        setattr(row, name, value)


def _line(ctx: ListContext, values: Mapping[str, Any], held: Any = None) -> None:
    """What a line is refused for when it is saved, whatever road saves it."""

    def said(name: str) -> Any:
        return values[name] if name in values else getattr(held, name, None)

    # on every road, not only where the form leaves it out
    if said("what_for") == LineFor.ASSET_SALE and not (
        sells_assets() or sold_elsewhere(ctx.db, ctx.tenant_id)
    ):
        raise FieldErrors({"what_for": NO_SALE_ACCOUNT})
    first, last = said("period_from"), said("period_to")
    if (first is None) != (last is None):
        raise FieldErrors({"period_to": PERIOD_HALF})
    if first is not None and last < first:
        raise FieldErrors({"period_to": PERIOD_ORDER})
    draft = ctx.db.get(InvoiceDraft, said("draft_id"))
    account = account_of(ctx.db, ctx.tenant_id, draft.billing_account_id)
    try:
        priced(said("quantity"), said("price"), said("discount"), account.minor_units)
    except ActionRefused as refused:
        field = {
            NOT_POSITIVE.message_id: "quantity",
            DISCOUNT_TOO_MUCH.message_id: "discount",
        }.get(refused.reason, "price")
        assert refused.word is not None
        raise FieldErrors({field: refused.word}) from None


def _new_line(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _line(ctx, values)
    ctx.db.add(InvoiceDraftLine(id=record_id, tenant_id=ctx.tenant_id, **values))


def _edit_line(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(InvoiceDraftLine, record_id)
    _line(ctx, values, row)
    for name, value in values.items():
        setattr(row, name, value)


def _draft_right(by: str | None) -> str | None:
    """The right that makes this draft. ``by``: a document somebody contributed;
    ``None`` for one nobody did."""
    if by is None:
        return "billing.invoice.draft"
    for entry in active_contributions(DRAFT_BY_DOCUMENT_POINT):
        if isinstance(entry, Partner) and entry.code == by:
            return str(entry.target)
    return None


def new_draft(
    ctx: ListContext,
    values: Mapping[str, Any],
    lines: Sequence[Mapping[str, Any]],
    *,
    line_ids: Sequence[UUID],
    by: str | None = None,
) -> UUID:
    """A draft made by another module's action, by the same rules as one typed.
    ``by`` names a contributed document: its right makes the draft (issuing,
    changing and withdrawing keep Billing's); without it, the right to write
    drafts. Header and lines are saved together or not at all."""
    right = _draft_right(by)
    if right is None or not ctx.can(right):
        raise ActionRefused(_gone())
    draft_id = uuid4()
    with conflict_savepoint(ctx.db):
        _new(ctx, draft_id, values)
        ctx.db.flush()
        for number, (line_id, line) in enumerate(
            zip(line_ids, lines, strict=True), start=1
        ):
            try:
                _new_line(
                    ctx, line_id, {**line, "draft_id": draft_id, "line_number": number}
                )
            except (
                ActionRefused,
                service.BillingRuleViolation,
                FieldErrors,
            ) as refused:
                refused.line_number = number  # so the caller can say which of its own
                raise
            ctx.db.get(InvoiceDraftLine, line_id).made_from_record = True
        ctx.db.flush()
    return draft_id


def _account_too(db: Any, tenant_id: UUID, draft_id: UUID) -> dict[type, list[UUID]]:
    """Issuing locks the billing account before anything of its money."""
    draft = InvoiceDraft
    return {
        models.BillingAccount: list(
            db.scalars(
                select(draft.billing_account_id).where(
                    draft.tenant_id == tenant_id, draft.id == draft_id
                )
            )
        )
    }


def asked_content(ctx: ListContext, draft_id: UUID) -> tuple[str, Decimal, str, str]:
    """(digest, total with tax, what an approver reads, currency) of a draft as
    it is."""
    draft = ctx.db.get(InvoiceDraft, draft_id)
    account = account_of(ctx.db, ctx.tenant_id, draft.billing_account_id)
    lines = lines_of(ctx.db, ctx.tenant_id, draft_id)
    on = draft.invoice_date or company_day(ctx.db, ctx.tenant_id, ctx.now)
    total = sum(
        (taxed(ctx.db, ctx.tenant_id, account, line, on)[2].amount for line in lines),
        Decimal(0),
    )
    digest = approval.content(
        draft.billing_account_id,
        draft.invoice_date,
        draft.due_date,
        draft.series_code,
        draft.note,
        total,
        *(
            getattr(line, name)
            for line in lines
            for name in (*_COPIED, "period_from", "period_to")
        ),
    )
    title = f"Invoice of {draft.currency_code} {total:,.2f}: {draft.note or ''}"
    return digest, total, title[:200], draft.currency_code


def _submit(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    digest, total, title, code = asked_content(ctx, UUID(str(record_id)))
    if not approval.needed(ctx.db, ctx.tenant_id, approval.INVOICE, total, code):
        raise ActionRefused(_NO_NEED)
    approval.approvals().submit(ctx, approval.INVOICE, str(record_id), digest, title)


def _approve(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    digest, _, _, _ = asked_content(ctx, UUID(str(record_id)))
    approval.approvals().approve(ctx, approval.INVOICE, str(record_id), digest)


def _is_draft(record: Mapping[str, Any]) -> bool:
    return str(record.get("status")) == "draft"


def _withdraw(ctx: ListContext, record_id: UUID, **pressed: Any) -> None:
    draft = ctx.db.get(InvoiceDraft, record_id)
    with acting(ctx.db, module, InvoiceDraft, "withdraw"):
        draft.status = DraftStatus.WITHDRAWN
    # whoever asked for approval, there is nothing left to approve
    approval.end_asks(ctx, approval.INVOICE, str(record_id), str(pressed["reason"]))


def _copyable(record: Mapping[str, Any]) -> bool:
    return str(record.get("status")) != "withdrawn"


def _issue(ctx: ListContext, record_id: UUID, **pressed: Any) -> None:
    from dotmac_billing.invoice_draft_issue import issue

    issue(ctx, record_id, **pressed)


#: What a copy takes over from a line. Not its period: the same days billed
#: twice is the mistake a copy would invite.
_COPIED: Final = (
    "line_number",
    "what_for",
    "description",
    "quantity",
    "price",
    "price_includes_tax",
    "tax_category",
    "discount",
)


# what stood on it may be billed again since: a copy would take it a second time
_WITHDRAWN_NOT_COPIED: Final = LocalizedText(
    "billing.invoice_draft.copy_withdrawn",
    "A withdrawn draft is not copied. Type a new one.",
)


_NO_NEED: Final = LocalizedText(
    "billing.invoice_draft.no_approval", "This one needs no approval"
)


def _gone() -> LocalizedText:
    return LocalizedText("billing.invoice_draft.gone", "The draft is not there")


_ALL_HELD: Final = LocalizedText(
    "billing.invoice_draft.copy_held",
    "Every line is made from another record, such as recorded time or a device's "
    "charge, which is not billed twice. Type the lines of a new draft.",
)


def _comes_along(line: Any) -> bool:
    """A typed line. One made from another record would bill that record a
    second time, and so would the sale of an asset."""
    return not line.made_from_record and str(line.what_for) != "asset_sale"


def _to_copy(ctx: ListContext, draft_id: UUID) -> list[Any]:
    lines = list(lines_of(ctx.db, ctx.tenant_id, draft_id))
    left = [line for line in lines if _comes_along(line)]
    if lines and not left:
        raise ActionRefused(_ALL_HELD)
    return left


def _copy_works(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Worked:
    """Which lines the copy takes and which it leaves out, before it is made."""
    found = lines_of(ctx.db, ctx.tenant_id, UUID(record_id))
    return Worked(
        columns=("Line", "In the copy"),
        rows=tuple(
            (
                f"{line.line_number}. {line.description}",
                "Yes" if _comes_along(line) else "Left out: billed only once",
            )
            for line in found
        ),
    )


def _copy(ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]) -> None:
    """A new draft of the same: no dates, to be checked and issued like any."""
    old = ctx.db.get(InvoiceDraft, UUID(str(record_id)))
    if old is None or old.tenant_id != ctx.tenant_id:
        raise ActionRefused(_gone())
    if old.status == DraftStatus.WITHDRAWN:
        raise ActionRefused(_WITHDRAWN_NOT_COPIED)
    made = InvoiceDraft(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        billing_account_id=old.billing_account_id,
        currency_code=old.currency_code,
        series_code=old.series_code,
        note=old.note,
    )
    found = _to_copy(ctx, old.id)  # before anything is written
    confirm_worked()
    ctx.db.add(made)
    ctx.db.flush()
    sold = LineFor.ASSET_SALE  # one asset is sold once
    for number, line in enumerate(
        (line for line in found if line.what_for != sold), start=1
    ):
        ctx.db.add(
            InvoiceDraftLine(
                id=uuid4(),
                tenant_id=ctx.tenant_id,
                draft_id=made.id,
                **{name: getattr(line, name) for name in _COPIED}
                | {"line_number": number},
            )
        )
    ctx.db.flush()


actions_of(
    InvoiceDraft,
    module=module,
    steps={
        "issue": Step(writes=(InvoiceDraftLine,), also=_account_too),
    },
)
carried_by(InvoiceDraft, "issue", _issue, inside=True, moves_value=True)
carried_by(InvoiceDraft, "withdraw", _withdraw, inside=True, moves_value=False)


NO_LINES: Final = _word("no_lines", "Add a line first")
NOTHING_TO_CLAIM: Final = _word("zero_total", "The invoice comes to nothing")
PERIODS_DIFFER: Final = _word(
    "periods_differ", "The lines of one invoice are for one period"
)
FUTURE_DATE: Final = _word("future_date", "The invoice date is not later than today")
OTHER_DAY: Final = _word("other_day", "An invoice is dated the day it is issued")
NOT_COVERED: Final = _word(
    "not_covered",
    "The customer's unused money does not cover it: a prepaid customer owes nothing",
)
NOT_POSSIBLE: Final = _word("not_possible", "This is not possible now")
_SAID: Final[dict[str, LocalizedText]] = {
    f"billing.{code}": _word(code, english)
    for code, english in (
        ("terms_missing", "The billing account has no payment terms"),
        ("customer_missing", "The billing account names no customer"),
        ("company_details_missing", "Set the company's name and address first"),
        ("company_tax_number_missing", "Set the company's tax number first"),
        ("customer_address_missing", "The customer has no main address"),
        ("customer_country_missing", "The customer's address has no country"),
        ("country_missing", "The tax jurisdiction names no country"),
        ("company_country_missing", "Set the company's country first"),
        ("tax_category_unmapped", "No tax is set for a line's category"),
        ("tax_rule_missing", "No tax rate is in force for a line"),
        ("tax_inclusive_differs", "A tax rate and its price disagree on VAT"),
        ("tax_on_tax", "A tax on another tax can't be invoiced yet"),
        ("tax_rate_missing", "A line names no tax rate"),
        ("payment_instructions_unset", "Say how invoices in this currency are paid"),
        ("tax_not_set_up", VAT_UNANSWERED),
        ("payment_account_unusable", "The bank account for invoices can't be used"),
        (
            "payment_account_without_banking",
            "No bank accounts are offered here: use Set bank details under Ways to pay",
        ),
        ("series_unknown", "There is no such number series"),
        ("due_before_issue", "The due date is before the invoice date"),
    )
}
_SAID["billing.posting_sale_account_unset"] = NO_SALE_ACCOUNT
_SAID["billing.prepaid_not_covered"] = NOT_COVERED
_SAID["billing.prepaid_invoice_not_covered"] = NOT_COVERED
ISSUE_WORDS: Final = (
    NO_LINES,
    NOTHING_TO_CLAIM,
    PERIODS_DIFFER,
    FUTURE_DATE,
    OTHER_DAY,
    NOT_COVERED,
    NOT_POSSIBLE,
    *_SAID.values(),
)


def _refusals() -> tuple[LocalizedText, ...]:
    return (*WORDS, *ISSUE_WORDS, *approval.WORDS)


DRAFT_LINE = resource(
    InvoiceDraftLine,
    create=_new_line,
    change=_edit_line,
    refusals=WORDS,
    computed=tuple(
        computed(name, label, _figures(position))
        for position, (name, label) in enumerate(
            (("net", "Without VAT"), ("vat", "VAT"), ("total", "Total"))
        )
    ),
)

DRAFT = resource(
    InvoiceDraft,
    # typed, changed and removed on the draft's own form
    lines=(DRAFT_LINE,),
    create=_new,
    change=_edit,
    refusals=_refusals(),
    actions=(
        record_action(
            "submit",
            LocalizedText("billing.invoice_draft.submit", "Submit for approval"),
            "billing.invoice.draft",
            _submit,
            applies_to=_is_draft,
            confirm=LocalizedText(
                "billing.invoice_draft.submit_confirm",
                "Ask for approval of this invoice?",
            ),
            refusals=(*approval.WORDS, _NO_NEED),
        ),
        record_action(
            "approve",
            LocalizedText("billing.invoice_draft.approve", "Approve"),
            "billing.invoice.issue",
            _approve,
            applies_to=_is_draft,
            confirm=LocalizedText(
                "billing.invoice_draft.approve_confirm",
                "Approve this invoice as it is?",
            ),
            refusals=approval.WORDS,
        ),
        record_action(
            "copy",
            LocalizedText("billing.invoice_draft.copy", "Copy to a new draft"),
            "billing.invoice.draft",
            _copy,
            works_out=_copy_works,
            applies_to=_copyable,
            confirm=LocalizedText(
                "billing.invoice_draft.copy_confirm",
                "A new draft without dates and periods. Lines made from another "
                "record and a sold asset's line are left out.",
            ),
            refusals=(_ALL_HELD, _WITHDRAWN_NOT_COPIED),
        ),
    ),
)

# ── A draft with its first line, for another module ───────────────────────────


def draft_with_line(
    ctx: ListContext,
    *,
    billing_account_id: UUID,
    what_for: LineFor,
    description: str,
    price: Decimal,
    tax_category: str,
    key: str,
    quantity: Decimal = Decimal(1),
    price_includes_tax: bool = False,
    note: str | None = None,
) -> UUID:
    """One new draft and its first line, both by the ordinary creates: their
    rights, checks and refusals. Both are saved or neither."""
    header = {"billing_account_id": str(billing_account_id), "note": note or ""}
    line = {
        "what_for": what_for.value,
        "description": description,
        "quantity": format(quantity, "f"),
        "price": format(price, "f"),
        "price_includes_tax": "1" if price_includes_tax else "0",
        "tax_category": tax_category,
    }
    try:
        with conflict_savepoint(ctx.db):
            made = send(ctx, DRAFT, "create", None, header, None, key=f"{key}:draft")
            assert made is not None
            line["draft_id"] = made
            send(ctx, DRAFT_LINE, "create", None, line, None, key=f"{key}:line")
    except FieldErrors as refused:
        # the boxes are these creates', not the asker's: the sentence alone
        error = next(iter(refused.errors.values()))
        raise SaidRefusal(error.word.default.format(**error.params)) from None
    return UUID(made)


__all__ = [
    "DRAFT",
    "DRAFT_BY_DOCUMENT_POINT",
    "DRAFT_LINE",
    "DRAFT_TABLES",
    "EXEMPT",
    "LINE_TAX_POINT",
    "DraftStatus",
    "InvoiceDraft",
    "InvoiceDraftLine",
    "LineFor",
    "LineTax",
    "Priced",
    "account_of",
    "draft_with_line",
    "lines_of",
    "live_lines",
    "money_of",
    "new_draft",
    "priced",
    "tax_partner",
    "taxed",
]
