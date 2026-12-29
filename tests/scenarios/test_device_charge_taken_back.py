"""A postpaid customer's charge for a device that stayed away, on the real
draft, issue and credit: taken back also from an invoice with other lines, and
only for what the device's own line still carries (D-808).

Device 21,500.00 and installation 32,250.00, VAT included: 53,750.00. The row
of the device is a stand-in with what the charge reads of it. Written new, not
run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_billing import (
    BillingPorts,
    CreditInvoice,
    billing_commands,
    line_still_carries,
)
from dotmac_billing.models import BillingDocument, DocumentLine
from dotmac_billing.money_buttons import NUMBERING
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key, run_command
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import func, select

from app.example.device_charge import CHARGING
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import BY_HAND, CREDIT, of


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _invoice_with_the_device(cast: Cast, held: Held, key: str) -> SimpleNamespace:
    """The charge's own draft, a second line added by hand, issued."""
    invoiced(cast, held, key, "postpaid")
    row = SimpleNamespace(
        id=uuid4(),
        serial_number="MADE-UP-1",
        charge_account=UUID(held.ids["account_of_customer"]),
        charge_amount=Decimal("21500.00"),
        charge_currency="NGN",
        charge_tax="std",
        charge_includes_tax=True,
        charged_at=datetime.now(UTC),
        charge_ref=None,
    )
    with cast.staff("desk", BY_HAND) as ctx:
        row.charge_ref = CHARGING.raise_charge(ctx, row)
    held.ids["draft"] = row.charge_ref.split(":")[1]
    with cast.staff("desk", BY_HAND) as ctx:
        make(
            ctx,
            held,
            f"{key}:installation",
            "installation",
            "invoice_draft_line",
            given={
                "draft_id": held.ids["draft"],
                "what_for": "installation",
                "description": "Installation",
                "quantity": "1",
                "price": "32250.00",
                "price_includes_tax": "true",
                "tax_category": "std",
                "discount": "",
                "period_from": "",
                "period_to": "",
            },
        )
    with cast.staff("desk", BY_HAND) as ctx:
        act(ctx, held, f"{key}:issue", "draft", "invoice_draft", "issue")
    with cast.staff("desk", BY_HAND) as ctx:
        draft = ctx.db.get(kind("invoice_draft").model, UUID(held.ids["draft"]))
        held.ids["invoice"] = str(draft.invoice_id)
    return row


def _device_line(ctx: object, invoice: UUID) -> UUID:
    return ctx.db.scalar(
        select(DocumentLine.id).where(
            DocumentLine.document_id == invoice,
            DocumentLine.total_amount == Decimal("21500.00"),
        )
    )


def _by_hand(cast: Cast, held: Held, amount: str, *, on_the_device: bool) -> None:
    """A person's credit note, on the device's line or on the invoice."""
    invoice = UUID(held.ids["invoice"])
    with cast.staff("finance", of(CREDIT)) as ctx:
        ref = f"by-hand:{uuid4()}"
        ports = BillingPorts(numbering=NUMBERING[0]() if NUMBERING else None)
        run_command(
            ctx,
            billing_commands(ports)["billing.invoice.credit"],
            CreditInvoice(
                invoice_id=invoice,
                total=Money.of(Decimal(amount), currency("NGN")),
                occurred_at=ctx.now,
                source_ref=ref,
                reason="Made up",
                actor_ref=ctx.actor_id,
                line_id=_device_line(ctx, invoice) if on_the_device else None,
            ),
            Key("message", ref),
        )


def _figures(cast: Cast, held: Held) -> tuple[Decimal, Decimal]:
    """(all credited on the invoice, what the device's line still carries)."""
    invoice = UUID(held.ids["invoice"])
    with cast.staff("finance", of(CREDIT)) as ctx:
        credited = ctx.db.scalar(
            select(func.coalesce(func.sum(BillingDocument.grand_total), 0)).where(
                BillingDocument.credits_document_id == invoice
            )
        )
        left = line_still_carries(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            invoice_id=invoice,
            line_id=_device_line(ctx, invoice),
        )
    return Decimal(credited), left


@pytest.mark.parametrize(
    ("first", "on_the_device", "after"),
    [
        (None, True, "21500.00"),
        ("5000.00", True, "21500.00"),
        ("21500.00", True, "21500.00"),
        # on the whole invoice: two fifths of it, 2,000.00, is the device's
        ("5000.00", False, "24500.00"),
    ],
)
def test_only_the_devices_line_is_taken_back(
    cast: Cast, first: str | None, on_the_device: bool, after: str
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    row = _invoice_with_the_device(cast, held, key)
    if first:
        _by_hand(cast, held, first, on_the_device=on_the_device)
    with cast.staff("desk", BY_HAND | of(CREDIT)) as ctx:
        CHARGING.take_back(ctx, row)
    assert _figures(cast, held) == (Decimal(after), Decimal(0))
    with cast.staff("desk", BY_HAND | of(CREDIT)) as ctx:
        assert not CHARGING.stands(ctx, row)
        CHARGING.take_back(ctx, row)  # a second press credits nothing
    assert _figures(cast, held)[0] == Decimal(after)
