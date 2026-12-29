"""A typed invoice, and a typed credit note, may wait for approval.

Off at the start. Billing keeps the settings, what was asked and the rule; the
asking and answering is the link with ``dotmac-approvals`` (``approvals_link``),
which runs where both do. Asked for and no link there: refused. A changed
document asks again. Invoices the system raises (prepaid, jobs) are not asked.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Final, Protocol
from uuid import UUID, uuid4

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.display import company_currency
from dotmac_kernel.doctype import reference
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.money import DEFAULT_ROUNDING
from dotmac_kernel.party_held import ignored, says
from dotmac_kernel.semantic_encoding import digest_of, encode_fields
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import DateTime, String, UniqueConstraint, Uuid, func, or_, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from dotmac_billing import models
from dotmac_billing.declared import APPROVALS_POINT
from dotmac_billing.models import SCHEMA, Base
from dotmac_billing.money_back import _BILLING, SettingValueType
from dotmac_billing.write_off import WRITE_OFF

#: What is asked about.
INVOICE: Final = "invoice"
CREDIT: Final = "credit_note"


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"billing.approval.{code}", english)


NOT_ASKED: Final = _word("not_asked", "It needs approval: ask for it first")
WAITING: Final = _word("waiting", "It is waiting for approval")
TURNED_DOWN: Final = _word("turned_down", "It was not approved: change it first")
DONE: Final = _word("done", "It is already approved")
NO_APPROVALS: Final = _word(
    "no_approvals", "It needs approval, and approvals are not switched on"
)
NOT_YOURS: Final = _word(
    "not_yours", "An earlier request is open: who asked for it withdraws it first"
)
OWN: Final = _word("own", "You asked for it: somebody else approves it")
NOT_ALLOWED: Final = _word("not_allowed", "You cannot approve this")
CANNOT_ASK: Final = _word(
    "cannot_ask", "Approval cannot be asked: see the approval settings"
)
WORDS: Final = (
    NOT_ASKED,
    WAITING,
    TURNED_DOWN,
    DONE,
    NO_APPROVALS,
    NOT_YOURS,
    OWN,
    NOT_ALLOWED,
    CANNOT_ASK,
)


class Approvals(Protocol):
    """What the link answers. ``what`` is INVOICE or CREDIT."""

    def submit(
        self,
        ctx: ListContext,
        what: str,
        subject_id: str,
        digest: str,
        title: str,
    ) -> None: ...

    def approve(
        self, ctx: ListContext, what: str, subject_id: str, digest: str
    ) -> None: ...

    def end(self, ctx: ListContext, what: str, subject_id: str, reason: str) -> None:
        """End the open or unused requests about a thing that has ended."""

    def cleared(
        self, ctx: ListContext, what: str, subject_id: str, digest: str
    ) -> None:
        """Refused unless exactly this content was approved and not yet used;
        marks it used, in the save that does the act."""


def _answering() -> Approvals | None:
    try:
        found = active_contributions(APPROVALS_POINT)
    except ContributionError:
        found = ()
    for entry in found:
        target = getattr(entry, "target", None)
        if target is not None:
            return target
    return None


def approvals() -> Approvals:
    """Fail closed: asked for, and nothing to answer, is refused."""
    found = _answering()
    if found is None:
        raise ActionRefused(NO_APPROVALS)
    return found


def end_asks(ctx: ListContext, what: str, subject_id: str, reason: str) -> None:
    """A thing that ended is not asked about any more. Where nothing answers
    approvals, nothing was asked."""
    found = _answering()
    if found is not None:
        found.end(ctx, what, subject_id, reason)


class ApprovalAsk(Base):
    """What approval was asked for: which content, and the run that answers."""

    __tablename__ = "document_approval_asks"
    __table_args__ = (
        UniqueConstraint("tenant_id", "run_id", name="uq_document_approval_asks_run"),
        {"schema": SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: INVOICE (a draft's id) or CREDIT (the credited invoice's).
    what: Mapped[str] = mapped_column(String(20), nullable=False)
    subject_id: Mapped[str] = mapped_column(String(60), nullable=False)
    content_digest: Mapped[str] = mapped_column(String(80), nullable=False)
    run_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


def _spec(key: str, kind: str, default: Any, label: str) -> SettingSpec[Any]:
    return SettingSpec(
        domain=_BILLING,
        key=key,
        value_type=SettingValueType(kind),
        default=default,
        min_value=0 if kind == "integer" else None,
        label=label,
        description=(
            "Needs the Approvals module; without it the document is refused."
            if kind == "boolean"
            else None
        ),
    )


INVOICE_NEEDS: Final = _spec(
    "typed_invoice_needs_approval",
    "boolean",
    False,
    "A typed invoice needs approval",
)
INVOICE_ABOVE: Final = _spec(
    "typed_invoice_approval_above",
    "integer",
    0,
    "Only above this amount, in the company's currency (0: every one)",
)
CREDIT_NEEDS: Final = _spec(
    "credit_note_needs_approval",
    "boolean",
    False,
    "A credit note, void, goodwill or write-off needs approval",
)
CREDIT_ABOVE: Final = _spec(
    "credit_note_approval_above",
    "integer",
    0,
    "Only above this amount, in the company's currency (0: every one)",
)
register_specs([INVOICE_NEEDS, INVOICE_ABOVE, CREDIT_NEEDS, CREDIT_ABOVE])


def needed(
    db: Session, tenant_id: UUID, what: str, total: Decimal, currency: str
) -> bool:
    on, above = (
        (INVOICE_NEEDS, INVOICE_ABOVE)
        if what == INVOICE
        else (CREDIT_NEEDS, CREDIT_ABOVE)
    )
    if not resolve(db, on, tenant_id=tenant_id):
        return False
    least = int(resolve(db, above, tenant_id=tenant_id))
    # the limit is in the company's own currency: any other always asks
    return not least or currency != company_currency(db, tenant_id) or total > least


def taken_off(db: Session, tenant_id: UUID, invoice_id: UUID) -> tuple[Decimal, int]:
    """What credit notes and goodwill already took off this invoice, and how many
    they are. A write-off is not one of them."""
    note = models.BillingDocument
    notes = db.execute(
        select(func.count(), func.coalesce(func.sum(note.grand_total), 0)).where(
            note.tenant_id == tenant_id, note.credits_document_id == invoice_id
        )
    ).one()
    grant = models.NonCashCreditGrant
    grants = db.execute(
        select(func.count(), func.coalesce(func.sum(grant.original_amount), 0)).where(
            grant.tenant_id == tenant_id,
            # goodwill on a settled invoice is tied to none, but says which
            or_(
                grant.restricted_document_id == invoice_id,
                grant.source_ref.like(f"invoice:{invoice_id}:%"),
            ),
            grant.category != WRITE_OFF,
        )
    ).one()
    return Decimal(notes[1]) + Decimal(grants[1]), notes[0] + grants[0]


def act_content(
    db: Session, tenant_id: UUID, act: str, invoice: Any, amount: Any, why: str
) -> str:
    """What an approval of a void, goodwill or write-off covers."""
    exact = Decimal(str(amount)).quantize(
        Decimal(1).scaleb(-invoice.minor_units), rounding=DEFAULT_ROUNDING
    )
    before = taken_off(db, tenant_id, invoice.id)[1]
    return content(act, invoice.id, exact, before, why.strip())


def gate(ctx: ListContext, act: str, invoice: Any, amount: Decimal, why: str) -> None:
    """The credit-note switch covers whatever else takes money off an invoice,
    so that none is a way round it. ``act``: "void", "goodwill", "write_off"."""
    before, _ = taken_off(ctx.db, ctx.tenant_id, invoice.id)
    if needed(ctx.db, ctx.tenant_id, CREDIT, amount + before, invoice.currency):
        approvals().cleared(
            ctx,
            CREDIT,
            str(invoice.id),
            act_content(ctx.db, ctx.tenant_id, act, invoice, amount, why),
        )


def content(*parts: object) -> str:
    said = encode_fields([(str(i), str(part)) for i, part in enumerate(parts)])
    return f"sha256:{digest_of('billing.approval.v1', said)[-64:]}"


# what a merge and a retiring do with each column that may name a person
says(ApprovalAsk.subject_id, ignored("another record, not a person"))


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        ApprovalAsk,
        "run_id",
        reference(
            "Approval run",
            why=(
                "The approval run of the approvals module for this document; no "
                "database key."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
