"""A project's time becomes a billing draft: the projects module asks, billing's
draft rules answer. The draft is for the customer's one account in that currency;
none, or several, is refused and a person writes it by hand."""

from __future__ import annotations

from uuid import UUID, uuid4

# declares "billing_account", which the draft below links to
from dotmac_billing import account_pages as _accounts  # noqa: F401
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.invoice_draft import (
    DRAFT_BY_DOCUMENT_POINT,
    LineFor,
    live_lines,
    new_draft,
)
from dotmac_billing.models import BillingAccount
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.lists import (
    ActionRefused,
    FieldErrors,
    ListContext,
    SaidRefusal,
)
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_projects import (
    TimeBill,
    TimeBilling,
    bind_time_billing,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

_ACCOUNT = T(
    "projects.bill.account",
    "The customer needs exactly one billing account in the rate's currency. "
    "Open one, or, if you bill these hours another way, mark them billed "
    "elsewhere.",
)


def _said(refused: Exception) -> str:
    """Billing's own sentence for what it refused."""
    if isinstance(refused, ActionRefused):
        word = refused.word
        return word.default if word is not None else refused.reason
    if isinstance(refused, FieldErrors):
        return " ".join(
            one.word.default.format(**one.params) for one in refused.errors.values()
        )
    return str(refused)


def _refused(refused: Exception, asked: TimeBill) -> SaidRefusal:
    said = _said(refused).rstrip(". ")
    number = getattr(refused, "line_number", None)
    if number is not None and len(asked.lines) > 1:
        line = asked.lines[number - 1]
        said += (
            f" (the {line.hours.normalize():f} h at {asked.currency} "
            f"{line.rate.normalize():f})"
        )
    return SaidRefusal(
        f"{said}. Send the hours back and correct them, or mark these hours billed "
        "elsewhere."
    )


def _draft(ctx: ListContext, asked: TimeBill) -> tuple[UUID, ...]:
    accounts = ctx.db.scalars(
        select(BillingAccount.id)
        .join(
            CustomerAccount,
            (CustomerAccount.tenant_id == BillingAccount.tenant_id)
            & (CustomerAccount.id == BillingAccount.customer_id),
        )
        .where(
            BillingAccount.tenant_id == ctx.tenant_id,
            BillingAccount.currency == asked.currency,
            CustomerAccount.party_id == asked.customer_party,
        )
        .limit(2)
    ).all()
    if len(accounts) != 1:
        raise ActionRefused(_ACCOUNT)
    lines = tuple(
        {
            "what_for": LineFor.SERVICE,
            "description": line.description,
            "period_from": line.first,
            "period_to": line.last,
            "quantity": line.hours,
            "price": line.rate,
            "price_includes_tax": False,
            "tax_category": asked.tax_category,
        }
        for line in asked.lines
    )
    made = tuple(uuid4() for _ in lines)
    try:
        new_draft(
            ctx,
            {
                "billing_account_id": accounts[0],
                "note": (
                    f"Time on {asked.project}, "
                    f"{asked.lines[0].first} to {asked.lines[0].last}"
                )[:500],
            },
            lines,
            line_ids=made,
            by=_BY,
        )
    except (ActionRefused, BillingRuleViolation, FieldErrors) as refused:
        raise _refused(refused, asked) from None
    return made


def _gone(db: Session, tenant_id: UUID, held: set[UUID]) -> set[UUID]:
    """Removed from their draft, or their draft withdrawn: billable again."""
    return held - live_lines(db, tenant_id, held)


_BY = "projects.time"

#: Runs exactly when projects and billing both do: the right to change a project
#: makes the draft of its hours.
module = ModuleManifest(
    code="example_time_billing",
    version="0.1.0",
    joins=("projects", "billing"),
    effects=("none",),
    contributions=(
        Contribution(DRAFT_BY_DOCUMENT_POINT, Partner(_BY, "projects.project.change")),
    ),
)


def install() -> None:
    bind_time_billing(TimeBilling(_draft, _gone))


__all__ = ["install"]
