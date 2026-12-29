"""What billing says is still open before a month closes. Read only; nothing of
accounting is imported."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.booking import KeptOrder, has_books, kept_not_sent
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Partner
from dotmac_kernel.display import company_zone
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_billing import models, passing, vat_sent
from dotmac_billing.account_holder import accounts_in_words
from dotmac_billing.daily_total import DAILY_TOTALS_ON, _day_of


def _level(key: str, label: str) -> SettingSpec[str]:
    return SettingSpec(
        domain=SettingDomain("billing"),
        key=key,
        value_type=SettingValueType.string,
        default="warn",
        label=label,
        description="nothing, warn, or block: the month does not close with any.",
        allowed={"nothing", "warn", "block"},
    )


MONTH_DRAFTS: Final = _level("month_drafts", "Invoices not issued at month close")
MONTH_UNUSED: Final = _level(
    "month_unused_payments", "Money not put on open invoices at month close"
)
MONTH_TOTALS: Final = _level("month_totals", "Daily totals not made at month close")
#: Kept at the start of a voiding's reason where the period is not billed again.
NOT_BILLED: Final = "[not billed again] "
# nothing clears such a line, so it never blocks a close
MONTH_NOT_BILLED: Final = SettingSpec(
    domain=SettingDomain("billing"),
    key="month_voided_not_billed",
    value_type=SettingValueType.string,
    default="warn",
    label="Periods voided and not billed again, at month close",
    description="nothing or warn.",
    allowed={"nothing", "warn"},
)
MONTH_SPECS: Final = (MONTH_DRAFTS, MONTH_UNUSED, MONTH_TOTALS, MONTH_NOT_BILLED)
register_specs(list(MONTH_SPECS))


def _after(db: Session, tenant_id: UUID, last: date) -> datetime:
    """The first moment after the month, by the company's clock."""
    return datetime.combine(
        last + timedelta(days=1), time.min, company_zone(db, tenant_id)
    )


class _Drafts:
    code = "billing_drafts"
    label = "Invoices not issued"
    right = "billing.invoice.read"
    level = MONTH_DRAFTS

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        """Drafts made up to the month's last day, earlier months too."""
        document = models.BillingDocument
        rows = db.scalars(
            select(document)
            .where(
                document.tenant_id == tenant_id,
                document.document_kind == "invoice",
                document.lifecycle == "draft",
                document.created_at < _after(db, tenant_id, last),
            )
            .order_by(document.created_at)
        )
        # typed ones have no total until they are issued
        from dotmac_billing.invoice_draft import DraftStatus, InvoiceDraft

        typed = db.scalars(
            select(InvoiceDraft)
            .where(
                InvoiceDraft.tenant_id == tenant_id,
                InvoiceDraft.status == DraftStatus.DRAFT,
                InvoiceDraft.created_at < _after(db, tenant_id, last),
            )
            .order_by(InvoiceDraft.created_at)
        )
        return [
            (
                f"Invoice of {x.grand_total:,.2f} {x.currency} is not issued",
                "billing.billing_invoice",
                str(x.id),
            )
            for x in rows
        ] + [
            (
                f"A typed {x.currency_code} invoice is not issued",
                "billing.invoice_draft",
                str(x.id),
            )
            for x in typed
        ]


class _Unused:
    code = "billing_unused_money"
    label = "Accounts with unused money beside an unpaid invoice"
    right = "billing.invoice.read"
    level = MONTH_UNUSED

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        """As the books stood at the end of the month, each currency by itself.
        A prepaid account owes nothing, so it is never named."""
        effect = models.PostingEffect
        group = models.PostingGroup
        until = _after(db, tenant_id, last)

        def positive(lane: str) -> dict[tuple[UUID, str], Any]:
            found = db.execute(
                select(
                    effect.billing_account_id,
                    effect.currency,
                    func.sum(effect.amount_delta),
                )
                .join(
                    group,
                    (group.tenant_id == effect.tenant_id)
                    & (group.id == effect.posting_group_id),
                )
                .where(
                    effect.tenant_id == tenant_id,
                    effect.lane == lane,
                    group.occurred_at < until,
                )
                .group_by(effect.billing_account_id, effect.currency)
                .having(func.sum(effect.amount_delta) > 0)
            )
            return {(row[0], row[1]): row[2] for row in found}

        unused, owed = positive("available_credit"), positive("receivable")
        scope = TenantScope(tenant_id)
        # what another customer passed on is not this one's unused money
        both = {
            key
            for key in unused.keys() & owed.keys()
            if unused[key] > passing.unused_on_parts_at(db, scope, key[0], until)
        }
        words = accounts_in_words(db, tenant_id, {account_id for account_id, _ in both})
        return [
            (
                f"{words[account_id]}: money not put on an open invoice",
                "billing.billing_account",
                str(account_id),
            )
            for account_id, _ in sorted(both, key=lambda x: (words[x[0]], x[1]))
        ]


class _NotBilled:
    code = "billing_voided_not_billed"
    label = "Invoices voided and not billed again"
    right = "billing.invoice.read"
    level = MONTH_NOT_BILLED

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        document, event = models.BillingDocument, models.DocumentEvent
        since = datetime.combine(first, time.min, company_zone(db, tenant_id))
        rows = db.execute(
            select(document.id, document.document_number)
            .join(
                event,
                (event.tenant_id == document.tenant_id)
                & (event.document_id == document.id),
            )
            .where(
                document.tenant_id == tenant_id,
                event.event_kind == "voided",
                event.reason.startswith(NOT_BILLED, autoescape=True),
                event.occurred_at >= since,
                event.occurred_at < _after(db, tenant_id, last),
            )
            .order_by(document.document_number)
        )
        return [
            (
                f"{number} is voided and its period is not billed again",
                "billing.billing_invoice",
                str(ident),
            )
            for ident, number in rows
        ]


class _Totals:
    code = "billing_daily_totals"
    label = "Days whose totals are not made"
    right = "billing.invoice.read"
    level = MONTH_TOTALS

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        days = sorted(
            {
                (_day_of(order), order.entry["currency"])
                for order in _unsent(db, tenant_id, last)
                if order.entry["lines"] and not order.here
            }
        )
        why = "not totalled"
        if vat_sent.switched_off():
            why += (
                ": the tax module is switched off; "
                "it is totalled and sent once that is switched on again"
            )
        return [(f"{day.isoformat()} {code}: {why}", "", "") for day, code in days]


class _TakenBack:
    """What this app's own books held and was taken back since they went away:
    no total can carry it. Listed, never a stop."""

    code = "billing_taken_back"
    label = "Taken back, still in the old books"
    right = "billing.invoice.read"
    level = None

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        return [
            (
                f"{_day_of(order).isoformat()} {order.owner} {order.document_id}: "
                "taken back, still in the old books",
                "",
                "",
            )
            for order in _unsent(db, tenant_id, last)
            if order.here or not order.entry["lines"]
        ]


def _unsent(db: Session, tenant_id: UUID, last: date) -> list[KeptOrder]:
    """What daily totals still have to carry. An application with books of its
    own makes none."""
    if has_books() or not resolve(db, DAILY_TOTALS_ON, tenant_id=tenant_id):
        return []
    return [o for o in kept_not_sent(db, tenant_id) if _day_of(o) <= last]


MONTH_ITEMS: Final = tuple(
    Partner(item.code, item)
    for item in (_Drafts(), _Unused(), _Totals(), _TakenBack(), _NotBilled())
)

__all__ = ["MONTH_ITEMS", "MONTH_SPECS"]
