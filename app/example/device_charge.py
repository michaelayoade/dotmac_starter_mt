"""What billing does about a customer's device that stays away, when a person
presses it: an account that pays after gets an invoice draft, a person issues
it; a prepaid one a waiting charge, paid from its money, no debt. Stock and the
device records work without any of this."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID, uuid4

# declares "billing_account", which the draft below links to
from dotmac_billing import (
    BilledChargeV1,
    BillingPorts,
    CreditInvoice,
    billing_commands,
    get_billed_charge,
    line_still_carries,
)
from dotmac_billing import account_pages as _accounts  # noqa: F401
from dotmac_billing.account_terms import get_effective_account_terms
from dotmac_billing.by_hand import SOURCE_KIND as BY_HAND
from dotmac_billing.errors import BillingError
from dotmac_billing.invoice_draft import (
    InvoiceDraft,
    InvoiceDraftLine,
    LineFor,
    new_draft,
)
from dotmac_billing.models import BillingAccount, BillingDocument
from dotmac_billing.money_buttons import NUMBERING
from dotmac_inventory.models import Item, Serial
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key, run_command
from dotmac_kernel.identity import normalize_serial
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.money import Money, currency
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_money_flows import (
    NO_LINE_VERSION,
    ChargeSource,
    ChargeV1,
    RatedChargeKeyV1,
    ask_for_charges,
    charge_state,
    lock_account,
    no_line_ref,
)
from dotmac_pon_access.contracts import DeviceCharge
from dotmac_pon_access.models import Ont
from dotmac_services.models import ServiceInstance
from dotmac_services.settings import (
    DEVICE_CHARGE,
    DEVICE_CHARGE_CURRENCY,
    DEVICE_CHARGE_INCLUDES_TAX,
    DEVICE_CHARGE_TAX,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

SOURCE_SYSTEM: Final = "pon_access"
SOURCE_KIND: Final = "device_not_returned"

_NOT_SET = T(
    "pon_access.charge.not_set",
    "Set the charge's amount (or the item's cost), currency and tax category.",
)
_ACCOUNT = T(
    "pon_access.charge.account",
    "The customer needs exactly one billing account in the charge's currency.",
)
_DRAFT_FIRST = T(
    "pon_access.charge.draft_first",
    "Remove the line from the invoice draft first, then press again.",
)
_BY_HAND = T(
    "pon_access.charge.by_hand",
    "Billing can't credit this charge by itself: settle it on the invoice.",
)


def _said(db: Session, tenant_id: UUID, spec: Any) -> Any:
    return resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id)


def _cost(db: Session, tenant_id: UUID, serial: str) -> tuple[Decimal, str] | None:
    found = db.execute(
        select(Item.standard_cost, Item.currency_code)
        .join(Serial, (Serial.item_id == Item.id) & (Serial.tenant_id == tenant_id))
        .where(
            Item.tenant_id == tenant_id,
            func.upper(func.trim(Serial.serial_number)) == normalize_serial(serial),
        )
    ).all()
    if len(found) != 1 or not found[0][0]:
        return None
    return Decimal(found[0][0]), str(found[0][1])


def _key(row: Ont) -> RatedChargeKeyV1:
    assert row.charged_at is not None
    return RatedChargeKeyV1(
        SOURCE_SYSTEM,
        SOURCE_KIND,
        str(row.id),
        str(int(row.charged_at.timestamp())),
    )


def _charge_of(row: Ont) -> ChargeV1:
    assert row.charge_account and row.charge_amount and row.charged_at
    code = str(row.charge_currency)
    return ChargeV1(
        key=_key(row),
        billing_account_id=row.charge_account,
        kind="one_off",
        description=f"Device not returned: {row.serial_number}",
        price=Money.of(row.charge_amount, currency(code)),
        price_includes_tax=bool(row.charge_includes_tax),
        tax_category=str(row.charge_tax),
        due_at=row.charged_at,
        starts_at=None,
        ends_at=None,
        service_ref=None,  # no service is ever stopped for it
        contract_line_ref=no_line_ref(_key(row)),
        contract_version=NO_LINE_VERSION,
        price_version_id=f"device:{code}",
    )


def _read(db: Session, tenant_id: UUID, key: RatedChargeKeyV1) -> ChargeV1 | None:
    row = db.scalar(
        select(Ont).where(
            Ont.tenant_id == tenant_id, Ont.id == UUID(key.source_fact_id)
        )
    )
    if row is None or row.charged_at is None or row.charge_taken_back_at:
        return None
    return _charge_of(row) if _key(row) == key else None


DEVICE_SOURCE: Final = ChargeSource(source_kind=SOURCE_KIND, read=_read)


def _billed(db: Session, tenant_id: UUID, row: Ont) -> BilledChargeV1 | None:
    """What billing has for this charge: its draft line, or the charge asked."""
    kind, _, rest = str(row.charge_ref).partition(":")
    if kind == "draft":
        source = ("billing", BY_HAND, rest.partition(":")[2], "1")
    else:
        key = _key(row)
        source = (SOURCE_SYSTEM, SOURCE_KIND, str(row.id), key.source_fact_version)
    return get_billed_charge(
        db,
        scope=TenantScope(tenant_id),
        source_system=source[0],
        source_kind=source[1],
        source_fact_id=source[2],
        source_fact_version=source[3],
    )


def _left(db: Session, tenant_id: UUID, billed: BilledChargeV1) -> Decimal:
    """What the charge's own line still carries; nothing once voided."""
    assert billed.invoice_id is not None
    if billed.voided:
        return Decimal(0)
    if billed.line_id is None:
        raise ActionRefused(_BY_HAND)
    return line_still_carries(
        db,
        scope=TenantScope(tenant_id),
        invoice_id=billed.invoice_id,
        line_id=billed.line_id,
    )


class _Charging:
    def price(self, ctx: ListContext, serial: str, service_ref: str) -> DeviceCharge:
        db, tenant = ctx.db, ctx.tenant_id
        said = str(_said(db, tenant, DEVICE_CHARGE) or "").strip()
        code = str(_said(db, tenant, DEVICE_CHARGE_CURRENCY) or "").strip().upper()
        tax = str(_said(db, tenant, DEVICE_CHARGE_TAX) or "").strip()
        amount: Decimal | None = None
        if said:
            try:
                amount = Decimal(said)
                currency(code)
            except (InvalidOperation, ValueError):
                raise ActionRefused(_NOT_SET) from None
        elif (cost := _cost(db, tenant, serial)) is not None:
            amount, code = cost
        if amount is None or not amount.is_finite() or amount <= 0 or not tax:
            raise ActionRefused(_NOT_SET)
        try:
            service = db.get(ServiceInstance, UUID(service_ref))
        except ValueError:
            service = None
        if service is None or service.tenant_id != tenant:
            raise ActionRefused(_ACCOUNT)
        accounts = db.scalars(
            select(BillingAccount.id)
            .where(
                BillingAccount.tenant_id == tenant,
                BillingAccount.customer_id == service.customer_id,
                BillingAccount.currency == code,
            )
            .limit(2)
        ).all()
        if len(accounts) != 1:
            raise ActionRefused(_ACCOUNT)
        return DeviceCharge(
            amount.quantize(Decimal("0.01")),
            code,
            tax,
            bool(_said(db, tenant, DEVICE_CHARGE_INCLUDES_TAX)),
            accounts[0],
        )

    def stands(self, ctx: ListContext, row: Ont) -> bool:
        """Whether the charge still asks for money or has it. The account is
        held first, so nothing is paid in between (D-770)."""
        lock_account(ctx.db, ctx.tenant_id, row.charge_account)
        billed = _billed(ctx.db, ctx.tenant_id, row)
        if billed is not None and billed.invoice_id is not None:
            return _left(ctx.db, ctx.tenant_id, billed) > 0
        kind, _, rest = str(row.charge_ref).partition(":")
        if kind != "draft":
            state = charge_state(ctx.db, ctx.tenant_id, _key(row))
            return state is None or state.state not in ("taken_back", "withdrawn")
        draft_id, _, line_id = rest.partition(":")
        draft = ctx.db.get(InvoiceDraft, UUID(draft_id))
        if draft is None or str(draft.status) not in ("draft", "issued"):
            return False  # the draft was given up
        # issued and billing knows nothing of the line: kept, a person looks
        return ctx.db.get(InvoiceDraftLine, UUID(line_id)) is not None

    def raise_charge(self, ctx: ListContext, row: Ont) -> str:
        lock_account(ctx.db, ctx.tenant_id, row.charge_account)
        terms = get_effective_account_terms(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            account_id=row.charge_account,
            at=ctx.now,
        )
        charge = _charge_of(row)
        if terms.contract_type.value == "prepaid":
            ask_for_charges(ctx, [charge], Key("form", f"device:{row.id}:{uuid4()}"))
            return "charge"
        line_id = uuid4()
        draft_id = new_draft(
            ctx,
            {
                "billing_account_id": row.charge_account,
                "note": charge.description,
            },
            (
                {
                    "what_for": LineFor.EQUIPMENT,
                    "description": charge.description,
                    "period_from": None,
                    "period_to": None,
                    "quantity": Decimal(1),
                    "price": row.charge_amount,
                    "price_includes_tax": charge.price_includes_tax,
                    "tax_category": charge.tax_category,
                },
            ),
            line_ids=(line_id,),
        )
        return f"draft:{draft_id}:{line_id}"

    def take_back(self, ctx: ListContext, row: Ont) -> None:
        if not self.stands(ctx, row):
            return  # nothing of it is asked any more
        billed = _billed(ctx.db, ctx.tenant_id, row)
        if billed is not None and billed.invoice_id is not None:
            left = _left(ctx.db, ctx.tenant_id, billed)
            self._credit(ctx, billed, left, row)
        elif str(row.charge_ref).startswith("draft:"):
            raise ActionRefused(_DRAFT_FIRST)
        # not yet invoiced: its source no longer asks it, and it is withdrawn

    def _credit(
        self, ctx: ListContext, billed: BilledChargeV1, left: Decimal, row: Ont
    ) -> None:
        """Its own line, for what that still carries: never more (D-808)."""
        assert billed.invoice_id is not None
        invoice = ctx.db.get(BillingDocument, billed.invoice_id)
        assert invoice is not None
        now: datetime = ctx.now
        source = f"device:{row.id}:{_key(row).source_fact_version}"
        # a credit note takes a number, as the invoice's own buttons do
        ports = BillingPorts(numbering=NUMBERING[0]() if NUMBERING else None)
        try:
            run_command(
                ctx,
                billing_commands(ports)["billing.invoice.credit"],
                CreditInvoice(
                    invoice_id=billed.invoice_id,
                    total=Money.of(left, currency(invoice.currency)),
                    occurred_at=now,
                    source_ref=source,
                    reason=f"The device {row.serial_number} came back.",
                    actor_ref=ctx.actor_id,
                    line_id=billed.line_id,
                ),
                Key("message", source),
            )
        except BillingError:
            raise ActionRefused(_BY_HAND) from None


CHARGING: Final = _Charging()

__all__ = ["CHARGING", "DEVICE_SOURCE"]
