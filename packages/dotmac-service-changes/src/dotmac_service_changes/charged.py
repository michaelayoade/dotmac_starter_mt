"""The move fee for an application that charges through money-flows: compose
``module_with_fee``. Only this file needs money-flows."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.commands import Key
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.money import Money, currency
from dotmac_money_flows import (
    CHARGE_PREVIEWS,
    CHARGE_SOURCES_POINT,
    NO_LINE_VERSION,
    ChargeSource,
    ChargeV1,
    RatedChargeKeyV1,
    WouldAsk,
    ask_for_charges,
    begun_with,
    may_charge,
    no_line_ref,
    open_charges,
    standing_charges,
    still_charging,
)
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_service_changes import ports
from dotmac_service_changes.contracts import ServiceChangeStatus
from dotmac_service_changes.fee import bind_asker, payer_of
from dotmac_service_changes.manifest import module
from dotmac_service_changes.models import ServiceChangeRequest

SOURCE_SYSTEM: Final = "service_changes"
SOURCE_KIND: Final = "move_fee"


def fee_key(request_id: UUID) -> RatedChargeKeyV1:
    return RatedChargeKeyV1(SOURCE_SYSTEM, SOURCE_KIND, str(request_id), "1")


def fee_charge(
    db: Session, tenant_id: UUID, row: ServiceChangeRequest
) -> ChargeV1 | None:
    """``None``: no fee agreed, not carried out, or nobody to ask."""
    if not row.move_fee or row.settled_at is None or row.service_id is None:
        return None
    payer = payer_of(db, tenant_id, row.service_id)
    if payer is None or row.move_fee_currency is None or not row.move_fee_tax:
        return None
    return ChargeV1(
        key=fee_key(row.id),
        billing_account_id=payer.billing_account_id,
        kind="one_off",
        description="Moving your service",
        price=Money.of(row.move_fee, currency(row.move_fee_currency)),
        price_includes_tax=bool(row.move_fee_includes_tax),
        tax_category=row.move_fee_tax,
        due_at=row.settled_at,
        starts_at=None,
        ends_at=None,
        service_ref=None,
        contract_line_ref=no_line_ref(fee_key(row.id)),
        contract_version=NO_LINE_VERSION,
        price_version_id=f"move:{row.move_fee_currency}",
    )


def read_fee(db: Session, tenant_id: UUID, key: RatedChargeKeyV1) -> ChargeV1 | None:
    row = db.scalar(
        select(ServiceChangeRequest).where(
            ServiceChangeRequest.tenant_id == tenant_id,
            ServiceChangeRequest.id == UUID(key.source_fact_id),
        )
    )
    return None if row is None else fee_charge(db, tenant_id, row)


def _ask(
    db: Session,
    row: ServiceChangeRequest,
    *,
    actor_ref: str,
    now: datetime,
) -> None:
    charge = fee_charge(db, row.tenant_id, row)
    # asked by itself: only while charging is on, and for moves done since
    if charge is None:
        return
    began = begun_with(db, row.tenant_id)
    if not may_charge(db, row.tenant_id, company_day(db, row.tenant_id, charge.due_at)):
        # it is never asked later: a person can still invoice it by hand
        row.stands = (
            f"Moving fee of {charge.price.currency.code} {charge.price.amount:,.2f} "
            "not charged: charging was off"
        )
        return
    ctx = ListContext(
        db=db,
        tenant_id=row.tenant_id,
        actor=None,
        actor_id=actor_ref,
        now=now,
        permissions=frozenset(),
        # asked by the run that carries the move out; no right comes with it
        audience=STAFF,
    )
    ask_for_charges(ctx, [charge], Key("job", f"move_fee:{row.id}"))
    # switched off meanwhile: refused and nothing saved; done again, not charged
    still_charging(db, row.tenant_id, began)


FEE_SOURCE: Final = ChargeSource(source_kind=SOURCE_KIND, read=read_fee)


class _NotCounted:
    """Named in the preview of switching charging on: not worked out there."""

    def would_ask(self, ctx: Any, from_day: date) -> tuple[WouldAsk, ...]:
        return (WouldAsk("Moving fees", 0, counted=False),)


NOT_COUNTED: Final = _NotCounted()


def unfinished_fees(db: Session, tenant_id: UUID) -> list[tuple[Any, ...]]:
    """Moving fees asked and not finished, told to subscriptions before an
    application stops charging (D-1231): ``(words, count, record kind, one
    record's id, holds)``."""
    keys = open_charges(db, tenant_id, SOURCE_SYSTEM)
    if keys:
        keys = standing_charges(db, tenant_id, keys)
    if not keys:
        return []
    words = "Moving fees asked and not finished (pay, withdraw or stop each)"
    return [(words, len(keys), "change_request", keys[0].source_fact_id, True)]


class _OpenFees:
    """A moving fee asked and not finished, or agreed and not carried out, holds
    the handover of the service's charging: after it nobody is charged here, and
    the fee would be dropped or the move would wait for ever (D-1269)."""

    def open(
        self, db: Session, tenant_id: UUID, contract_id: UUID, now: datetime
    ) -> list[str]:
        services = ports.services_side()
        if services is None:
            return []
        keys = open_charges(db, tenant_id, SOURCE_SYSTEM)
        if keys:
            keys = standing_charges(db, tenant_id, keys)
        asked = {UUID(key.source_fact_id) for key in keys}
        rows = db.scalars(
            select(ServiceChangeRequest).where(
                ServiceChangeRequest.tenant_id == tenant_id,
                ServiceChangeRequest.service_id.is_not(None),
                ServiceChangeRequest.move_fee.is_not(None),
                or_(
                    ServiceChangeRequest.status == ServiceChangeStatus.APPROVED,
                    ServiceChangeRequest.id.in_(asked),
                ),
            )
        )
        said = set()
        for row in rows:
            held = services.subscription_of(db, tenant_id, row.service_id)
            if held != contract_id:
                continue
            said.add(
                "A moving fee is asked and not finished: have it paid, voided or "
                "stopped."
                if row.id in asked
                else "A move with a fee is agreed: carry it out or cancel it first."
            )
        return sorted(said)


bind_asker(_ask)

#: As ``module``, for an application that charges through money-flows: a move
#: may carry a fee.
module_with_fee = replace(
    module,
    dependencies=(*module.dependencies, "money_flows"),
    # what is asked and open is told to subscriptions where they run
    works_with=(*module.works_with, "subscriptions"),
    contributions=(
        *module.contributions,
        Contribution(CHARGE_SOURCES_POINT, FEE_SOURCE),
        Contribution(
            "subscriptions.use_of_service",
            Partner("service_changes", _OpenFees(), part="service changes"),
        ),
        Contribution(
            "subscriptions.unasked_use",
            Partner("service_changes", unfinished_fees, part="service changes"),
        ),
        Contribution(
            CHARGE_PREVIEWS,
            Partner("service_changes", NOT_COUNTED, part="service changes"),
        ),
    ),
    jobs=tuple(
        # asking the fee: money on the account pays it at once.
        # funding.use and funding.release aren't reached today
        replace(
            job,
            permissions=(
                *job.permissions,
                "billing.invoice.issue",
                "billing.payment.spread",
                "billing.funding.hold",
                "billing.funding.use",
                "billing.funding.release",
                "billing.tax.record",
            ),
        )
        if job.code == "carry_changes"
        else job
        for job in module.jobs
    ),
)

__all__ = ["FEE_SOURCE", "NOT_COUNTED", "module_with_fee"]
