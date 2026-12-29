"""Issue on a typed draft: everything is worked out again, shown, and saved in
one go by billing's own issue command (`by_hand`).

Every refusal comes before anything is determined or stored, so a refused press
leaves the draft as it was.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, TypedDict
from uuid import UUID

from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.booking import LedgerRefusal, bound_ledger, has_books
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key, run_command
from dotmac_kernel.display import company_country, company_day, load_display
from dotmac_kernel.exceptions import (
    BadRequestError,
    ConflictError,
    DomainError,
    ForbiddenError,
)
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.lists import ActionRefused, ListContext, SaidRefusal, Worked
from dotmac_kernel.money import Money
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select

from dotmac_billing import approval, models, service
from dotmac_billing.account_terms import (
    AccountTermsV1,
    collection_timing_of,
    customer_of_account,
    get_effective_account_terms,
    payment_days_at,
)
from dotmac_billing.asset_sales import sells_assets, sold_elsewhere
from dotmac_billing.by_hand import (
    SOURCE_KIND,
    ByHandLine,
    InvoiceDetails,
    IssueByHand,
    as_agreed,
    pays_in_advance,
    unused_money,
)
from dotmac_billing.contracts import (
    AcceptRatedObligationV1,
    AcceptRatedObligationV3,
    CollectionTiming,
    DiscountSnapshotV1,
    DueDateBasisStatus,
    DueDateBasisV1,
    ServicePeriodEvidenceV1,
    ServicePeriodStatus,
)
from dotmac_billing.documents import (
    DocumentsRefused,
    paid_by,
    parties,
    refusing,
    series_of,
    taxes,
    untaxed,
)
from dotmac_billing.errors import BillingError, BillingRuleViolation
from dotmac_billing.invoice_draft import (
    _SAID,
    FUTURE_DATE,
    NO_LINES,
    NO_SALE_ACCOUNT,
    NO_TAX,
    NOT_POSSIBLE,
    NOTHING_TO_CLAIM,
    OTHER_DAY,
    PERIODS_DIFFER,
    TAX_REFUSED,
    DraftStatus,
    InvoiceDraft,
    LineFor,
    account_of,
    asked_content,
    lines_of,
    money_of,
    priced,
    tax_partner,
    taxed,
)
from dotmac_billing.paid_twice import SAME_LINES_DAYS
from dotmac_billing.posting_store import sale_account_shown


def invoice_details(
    db: Any,
    tenant_id: UUID,
    *,
    billing_account_id: UUID,
    currency_code: str,
    day: date,
    category: str,
    taxed: bool,
    prepaid: bool,
    series: str | None,
) -> InvoiceDetails:
    """What the paper of a typed invoice says, as every invoice of the company
    does (``documents``)."""

    def work() -> InvoiceDetails:
        customer_id = customer_of_account(
            db, scope=TenantScope(tenant_id), account_id=billing_account_id
        )
        if customer_id is None:
            raise BillingRuleViolation(
                "customer_missing", "The billing account names no customer."
            )
        country: str | None = company_country(db, tenant_id)
        if not country and (giver := taxes()) is not None:
            country = giver.country(db, tenant_id, category, day)
        seller, customer = parties(
            db, tenant_id, customer_id, taxed=taxed, country=country
        )
        return InvoiceDetails(
            seller_snapshot=seller,
            customer_snapshot=customer,
            payment_instructions=paid_by(db, tenant_id, currency_code, prepaid=prepaid),
            series_code=series_of(db, tenant_id, series),
            timezone=str(load_display(db, tenant_id).timezone),
        )

    return refusing(work)


def _said(error: BillingError) -> ActionRefused:
    return ActionRefused(_SAID.get(error.code, NOT_POSSIBLE))


@dataclass(frozen=True)
class _Ready:
    """A draft worked out: what will be charged, before anything is stored."""

    draft: Any
    account: Any
    lines: tuple[Any, ...]
    #: (without VAT, VAT, total) of each line.
    figures: tuple[tuple[Any, Any, Any], ...]
    issued: datetime
    day: date
    terms: AccountTermsV1
    details: InvoiceDetails
    #: Unused money must cover it: the customer pays in advance.
    covered: bool

    @property
    def prepaid(self) -> bool:
        return self.terms.contract_type.value == "prepaid"

    @property
    def total(self) -> Decimal:
        return sum((gross.amount for _, _, gross in self.figures), Decimal(0))


def _issued_at(ctx: ListContext, draft: Any) -> tuple[datetime, date]:
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    day = draft.invoice_date or today
    if day > today:
        raise ActionRefused(FUTURE_DATE)
    if day == today:
        return ctx.now, day
    if not resolve(ctx.db, service.OTHER_DATE, tenant_id=ctx.tenant_id):
        raise ActionRefused(OTHER_DAY)
    zone = load_display(ctx.db, ctx.tenant_id).timezone
    return datetime.combine(day, ctx.now.astimezone(zone).time(), zone), day


def _ready(ctx: ListContext, draft_id: UUID) -> _Ready:
    db, tenant_id = ctx.db, ctx.tenant_id
    scope = TenantScope(tenant_id)
    draft = db.get(InvoiceDraft, draft_id)
    account = account_of(db, tenant_id, draft.billing_account_id)
    lines = tuple(lines_of(db, tenant_id, draft_id))
    if not lines:
        raise ActionRefused(NO_LINES)
    if len({(line.period_from, line.period_to) for line in lines}) > 1:
        raise ActionRefused(PERIODS_DIFFER)
    # an account that isn't set is refused by the posting; the preview says it
    if any(line.what_for == LineFor.ASSET_SALE for line in lines) and not (
        sells_assets() or sold_elsewhere(db, tenant_id)
    ):
        raise ActionRefused(NO_SALE_ACCOUNT)
    issued, day = _issued_at(ctx, draft)
    try:
        terms = get_effective_account_terms(
            db, scope=scope, account_id=account.id, at=issued
        )
    except BillingError:
        raise ActionRefused(_SAID["billing.terms_missing"]) from None
    prepaid = terms.contract_type.value == "prepaid"
    # covered or refused also where the customer pays in advance only today
    covered = pays_in_advance(db, scope, account.id, dated=issued)
    figures = tuple(taxed(db, tenant_id, account, line, day) for line in lines)
    if sum(gross.amount for _, _, gross in figures) <= 0:
        raise ActionRefused(NOTHING_TO_CLAIM)
    try:
        details = invoice_details(
            db,
            tenant_id,
            billing_account_id=account.id,
            currency_code=account.currency,
            day=day,
            category=lines[0].tax_category,
            taxed=any(vat.amount for _, vat, _ in figures),
            prepaid=prepaid,
            series=draft.series_code,
        )
    except BillingError as error:
        raise _said(error) from None
    return _Ready(draft, account, lines, figures, issued, day, terms, details, covered)


def _same_lines_on(ctx: ListContext, ready: _Ready) -> date | None:
    """The day of a standing invoice to this account with the same lines, lately:
    a copied draft keeps words like a month's name."""
    days = int(resolve(ctx.db, SAME_LINES_DAYS, tenant_id=ctx.tenant_id))
    if days <= 0:
        return None
    document, line = models.BillingDocument, models.DocumentLine
    event = models.DocumentEvent
    voided = select(event.document_id).where(
        event.tenant_id == ctx.tenant_id, event.event_kind == "voided"
    )
    rows = ctx.db.execute(
        select(document.id, document.issued_at, line.description, line.pre_tax_amount)
        .join(line, line.document_id == document.id)
        .where(
            document.tenant_id == ctx.tenant_id,
            line.tenant_id == ctx.tenant_id,
            document.billing_account_id == ready.account.id,
            document.document_kind == "invoice",
            document.issued_at >= ctx.now - timedelta(days=days),
            document.id.not_in(voided),
        )
        .order_by(document.issued_at.desc())
    )
    found: dict[UUID, tuple[datetime, list[tuple[str, Decimal]]]] = {}
    for key, issued, words, amount in rows:
        found.setdefault(key, (issued, []))[1].append((words, amount))
    wanted = sorted(
        (item.description, net.amount)
        for item, (net, _, _) in zip(ready.lines, ready.figures, strict=True)
    )
    return next(
        (
            company_day(ctx.db, ctx.tenant_id, at)
            for at, lines in found.values()
            if sorted(lines) == wanted
        ),
        None,
    )


def _booked_on(ctx: ListContext, day: date) -> date:
    """The day the books take a sale dated ``day``; ``day`` without books."""
    try:
        posts_on = getattr(bound_ledger(), "posts_on", None)
    except LedgerRefusal:
        return day
    return day if posts_on is None else posts_on(ctx.db, ctx.tenant_id, day)


def works(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Worked:
    """What Issue will make of the draft now."""
    ready = _ready(ctx, UUID(record_id))
    if (
        has_books()
        and any(line.what_for == LineFor.ASSET_SALE for line in ready.lines)
        and sale_account_shown(ctx.db, ctx.tenant_id) is None
    ):
        raise ActionRefused(NO_SALE_ACCOUNT)
    code = ready.account.currency
    net, vat, total = (
        sum((row[position].amount for row in ready.figures), Decimal(0))
        for position in range(3)
    )
    unused = unused_money(ctx.db, TenantScope(ctx.tenant_id), ready.account)
    again = _same_lines_on(ctx, ready)
    booked_on = _booked_on(ctx, ready.day)
    return Worked(
        columns=("Line", "Without VAT", "VAT", "Total"),
        rows=tuple(
            (line.description, f"{a.amount:,}", f"{b.amount:,}", f"{c.amount:,}")
            for line, (a, b, c) in zip(ready.lines, ready.figures, strict=True)
        )
        + (
            ((f"The same lines were invoiced on {again.isoformat()}", "", "", ""),)
            if again
            else ()
        )
        + (
            (
                (
                    f"Dated {ready.day.isoformat()}, in a closed month: booked on "
                    f"{booked_on.isoformat()}. VAT goes in the return for "
                    f"{ready.day.isoformat()}, or the next one if that is filed",
                    "",
                    "",
                    "",
                ),
            )
            if booked_on != ready.day
            else ()
        ),
        totals=(
            (f"Without VAT {code}", net),
            (f"VAT {code}", vat),
            (f"Total {code}", total),
            (f"Unused money put on it {code}", min(unused, total)),
            # a prepaid invoice is issued only when nothing is missing
            *(
                ((f"Missing {code}", total - unused),)
                if ready.covered and unused < total
                else ()
            ),
        ),
    )


def _period(ctx: ListContext, line: Any) -> ServicePeriodEvidenceV1:
    if line.period_from is None:
        return ServicePeriodEvidenceV1(ServicePeriodStatus.NOT_APPLICABLE)
    zone = load_display(ctx.db, ctx.tenant_id).timezone
    return ServicePeriodEvidenceV1(
        ServicePeriodStatus.VERIFIED,
        datetime.combine(line.period_from, time.min, zone),
        datetime.combine(line.period_to + timedelta(days=1), time.min, zone),
    )


class _Charge(TypedDict):
    """What both versions of the accepted charge say."""

    scope: TenantScope
    billing_account_id: UUID
    contract_line_ref: str
    contract_version: str
    charge_component: str
    source_system: str
    source_kind: str
    source_fact_id: str
    source_fact_version: str
    subject_ref: str
    service_ref: str | None
    service_period: ServicePeriodEvidenceV1
    collection_timing: CollectionTiming
    pre_tax_amount: Money
    tax_amount: Money
    total_amount: Money
    rated_at: datetime
    price_version_id: str
    exempt: bool


def _charged(
    ctx: ListContext, ready: _Ready, line: Any, figures: tuple[Any, Any, Any]
) -> ByHandLine:
    """One line's charge with its tax evidence, and how it is printed."""
    account = ready.account
    places = account.minor_units
    found = priced(line.quantity, line.price, line.discount, places)
    source_ref = f"billing.by_hand:{line.id}"
    net, vat, gross = figures
    evidence: tuple[Any, ...] = ()
    sources: tuple[Any, ...] = ()
    partner = tax_partner()
    if partner is not None:
        try:
            net, vat, gross, evidence, sources = partner.determine(
                ctx.db,
                ctx.tenant_id,
                billing_account_id=account.id,
                category=line.tax_category,
                amount=money_of(found.amount, account),
                price_includes_tax=line.price_includes_tax,
                day=ready.day,
                source_ref=source_ref,
                at=ready.issued,
                # a prepaid customer pays the whole amount: not asked
                expect_withheld=not ready.prepaid,
            )
        except BillingError as error:
            raise _said(error) from None
    else:
        try:
            untaxed(ctx.db, ctx.tenant_id)
        except DocumentsRefused:
            raise ActionRefused(NO_TAX) from None
    if (net.amount, vat.amount, gross.amount) != tuple(f.amount for f in figures):
        raise ActionRefused(TAX_REFUSED)
    # A discount is kept as one where the price is before VAT; a price with VAT
    # holds it already, and the line's words say it.
    off = Decimal(0) if line.price_includes_tax else found.discount
    charge = _Charge(
        scope=TenantScope(ctx.tenant_id),
        billing_account_id=account.id,
        contract_line_ref=source_ref,
        contract_version="1",
        charge_component=str(line.what_for.value),
        source_system="billing",
        source_kind=SOURCE_KIND,
        source_fact_id=str(line.id),
        source_fact_version="1",
        subject_ref=f"invoice_draft:{ready.draft.id}",
        service_ref=None,
        service_period=_period(ctx, line),
        collection_timing=collection_timing_of(ready.terms),
        pre_tax_amount=net,
        tax_amount=vat,
        total_amount=gross,
        rated_at=ready.issued,
        price_version_id=SOURCE_KIND,
        exempt=partner is None or line.tax_category == "exempt",
    )
    obligation: AcceptRatedObligationV1
    if partner is None:
        obligation = AcceptRatedObligationV1(**charge)
        off = Decimal(0)
    else:
        discounts = (
            (
                DiscountSnapshotV1(
                    "line_discount", "Discount", money_of(off, account), SOURCE_KIND
                ),
            )
            if off
            else ()
        )
        obligation = AcceptRatedObligationV3(
            **charge,
            tax_evidence=evidence,
            commercial_sources=sources,
            discounts=discounts,
        )
    as_typed = (
        len(ready.lines) > 1
        and not line.price_includes_tax
        and line.price == money_of(line.price, account).amount
    )
    if as_typed:
        count, unit = line.quantity, money_of(line.price, account)
        words = line.description
    else:
        count, unit = Decimal(1), money_of(net.amount + off, account)
        words = _words(line, found.discount, account.minor_units, partner is not None)
    return ByHandLine(obligation, words, count, unit)


def _words(line: Any, discount: Decimal, places: int, vat: bool) -> str:
    """The description of a line printed as one of its charge. ``vat``: a tax
    module answers; without one no price is said to hold VAT."""
    said = []
    if line.quantity != 1 or line.price_includes_tax or discount:
        with_vat = " with VAT" if vat and line.price_includes_tax else ""
        price = as_agreed(line.price, places)
        said.append(f"{line.quantity.normalize():f} x {price}{with_vat}")
    if discount:
        said.append(f"less {as_agreed(discount, places)}")
    return f"{line.description} ({', '.join(said)})" if said else line.description


def _due(ctx: ListContext, ready: _Ready) -> tuple[datetime, DueDateBasisV1]:
    zone = load_display(ctx.db, ctx.tenant_id).timezone
    issued = ready.issued
    typed = None if ready.prepaid else ready.draft.due_date
    if typed is not None:
        due = datetime.combine(typed, issued.astimezone(zone).time(), zone)
        authority, evidence = "billing.invoice_draft", f"draft:{ready.draft.id}"
        code, version, policy = "date", typed.isoformat(), "typed_date"
    else:
        days = 0
        if not ready.prepaid:
            days = payment_days_at(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                account_id=ready.account.id,
                at=issued,
            )
        due = issued + timedelta(days=days)
        authority, evidence = "billing.account_terms", f"payment_days:{days}"
        code, version, policy = "days", str(days), "issue_plus_days"
    return due, DueDateBasisV1(
        DueDateBasisStatus.VERIFIED,
        source_authority=authority,
        evidence_ref=evidence,
        payment_terms_code=code,
        payment_terms_version=version,
        issued_at=issued,
        effective_at=due,
        timezone=str(zone),
        derivation_policy=policy,
        derivation_version="1",
    )


def issue(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str,
    day: Any,
    values: Mapping[str, Any],
) -> None:
    """Runs as the draft's "issue": the draft and its account are locked."""
    from dotmac_billing.money_buttons import NUMBERING
    from dotmac_billing.money_commands import BillingPorts, billing_commands

    confirm_worked("issue", str(record_id))
    ready = _ready(ctx, record_id)
    digest, total, _, code = asked_content(ctx, record_id)
    if approval.needed(ctx.db, ctx.tenant_id, approval.INVOICE, total, code):
        approval.approvals().cleared(ctx, approval.INVOICE, str(record_id), digest)
    charged = tuple(
        _charged(ctx, ready, line, figures)
        for line, figures in zip(ready.lines, ready.figures, strict=True)
    )
    due_at, basis = _due(ctx, ready)
    value = IssueByHand(
        billing_account_id=ready.account.id,
        draft_id=ready.draft.id,
        lines=charged,
        seller_snapshot=ready.details.seller_snapshot,
        customer_snapshot=ready.details.customer_snapshot,
        payment_instructions=ready.details.payment_instructions,
        timezone=ready.details.timezone,
        series_code=ready.details.series_code,
        reference_date=ready.day,
        due_at=due_at,
        due_date_basis=basis,
        actor_ref=str(ctx.actor_id),
        occurred_at=ready.issued,
    )
    ports = BillingPorts(numbering=NUMBERING[0]() if NUMBERING else None)
    command = billing_commands(ports)["billing.invoice.issue"]
    try:
        done = run_command(ctx, command, value, key)
    except ForbiddenError:
        raise ActionForbidden("billing_invoice_issue") from None
    except BillingError as error:
        raise _said(error) from None
    except (ConflictError, BadRequestError) as error:
        raise SaidRefusal(str(error)) from None  # the person's own sentence
    except DomainError:
        raise ActionRefused(NOT_POSSIBLE) from None
    ready.draft.status = DraftStatus.ISSUED
    ready.draft.invoice_id = done.record_id
    ctx.db.flush()


__all__ = ["InvoiceDetails", "issue", "works"]
