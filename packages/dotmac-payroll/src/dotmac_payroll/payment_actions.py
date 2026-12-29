"""The payments payroll made: recording one for tax, pension and the like, and
taking a whole one back. No person's name and no salary is shown here.

"Take back" also undoes salaries noted as paid by hand by mistake; that asks the
right to pay salaries as well."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.exceptions import ConflictError, ForbiddenError
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select

from dotmac_payroll import service, settlement_books, web
from dotmac_payroll.models import (
    PayrollCalculation,
    PayrollLiability,
    PayrollPayment,
    PayrollRun,
)
from dotmac_payroll.ports import PAYROLL_BANK

_REFUSALS = (
    service.PayrollNotFound,
    service.PayrollConflict,
    service.PayrollRuleViolation,
)
_RETURNED = "returned"


def statutory_only(viewer: Viewer) -> Any:
    """What somebody who may not see salary runs sees of the payments."""
    return PayrollPayment.kind == settlement_books.STATUTORY


def bank_accounts(ctx: ListContext) -> list[tuple[str, str]]:
    found = active_contributions(PAYROLL_BANK)
    return list(found[0].target.options(ctx)) if found else []


#: Offered only where no bank accounts are kept.
OUTSIDE = "outside"


def paid_from_choices(ctx: ListContext) -> list[tuple[str, str]]:
    if not active_contributions(PAYROLL_BANK):
        return [(OUTSIDE, "Not through a listed account")]
    return bank_accounts(ctx)


def paid_from(given: Any) -> UUID | None:
    return None if str(given) == OUTSIDE else UUID(str(given))


def _field(name: str, label: str, kind: str = "text", **how: Any) -> ActionField:
    return ActionField(
        name, T(f"payroll.field.{name}", label), kind, required=True, **how
    )


Group = tuple[str, str, str, list[tuple[UUID, date, date, Decimal]]]


def _due(ctx: ListContext) -> dict[str, Group]:
    """``{choice: (account, receiver, currency, open months oldest first)}``."""
    rows = ctx.db.execute(
        select(
            PayrollLiability.id,
            PayrollLiability.liability_account_ref,
            PayrollLiability.beneficiary_ref,
            PayrollLiability.currency_code,
        )
        .join(
            PayrollCalculation,
            PayrollCalculation.id == PayrollLiability.calculation_id,
        )
        .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
        .where(
            PayrollLiability.tenant_id == ctx.tenant_id,
            PayrollRun.status == "finalized",
            PayrollLiability.beneficiary_type == "external",
            PayrollLiability.settlement_mode == "external",
        )
    ).all()
    currency = {row[0]: row[3] for row in rows}
    found: dict[str, Group] = {}
    for account, receiver in sorted({(row[1], row[2]) for row in rows}):
        for month in settlement_books.open_months(
            ctx.db, ctx.tenant_id, account, receiver
        ):
            code = currency[month[0]]
            choice = json.dumps([account, receiver, code])
            found.setdefault(choice, (account, receiver, code, []))[3].append(month)
    return found


def _owed_choices(ctx: ListContext) -> list[tuple[str, str]]:
    return [
        (
            choice,
            f"{receiver} · {account} · {sum(m[3] for m in months)} {code}, "
            f"{months[0][1]} to {max(m[2] for m in months)}",
        )
        for choice, (account, receiver, code, months) in _due(ctx).items()
    ]


ASK = (
    _field("owed", "What is paid", "select", options=_owed_choices),
    _field("paying", "Amount", "number", value_type="decimal"),
    _field("paid_from", "Bank account", "select", options=paid_from_choices),
    _field("paid_day", "Day paid", "date"),
    _field("bank_reference", "Reference", max_length=200),
)


def make(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """Record a statutory payment: the amount fills the oldest months first."""
    held = ctx.db.get(PayrollPayment, record_id)
    if held is not None and held.tenant_id == ctx.tenant_id:
        return record_id  # the same press again
    group = _due(ctx).get(str(values["owed"]))
    if group is None:
        raise ConflictError("Choose what is paid.", code="blocked")
    account, receiver, _, months = group
    try:
        left = Decimal(str(values["paying"]))
        from_account = paid_from(values["paid_from"])
        paid_on = date.fromisoformat(str(values["paid_day"]))
    except (InvalidOperation, ValueError):
        raise ConflictError(
            "Say the amount, account and day.", code="blocked"
        ) from None
    if not left.is_finite() or not 0 < left <= sum(month[3] for month in months):
        raise ConflictError("Never more than is open.", code="blocked")
    split = []
    for liability_id, _, _, open_ in months:
        if left <= 0:
            break
        split.append((liability_id, min(open_, left)))
        left -= split[-1][1]
    try:
        settlement_books.record_statutory(
            ctx,
            record_id,
            account,
            receiver,
            from_account,
            paid_on,
            str(values["bank_reference"]),
            split,
            f"form:{record_id}",
        )
    except _REFUSALS as exc:
        raise ConflictError(str(exc), code="blocked") from exc
    return record_id


def _take_back(
    ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]
) -> None:
    try:
        payment_id = UUID(str(record_id))
        day = date.fromisoformat(str(values["came_back"]))
    except ValueError:
        raise ConflictError("Say the day.", code="blocked") from None
    returned = str(values["how"]) == _RETURNED
    why, key = str(values["why"]), f"back:{payment_id}"
    held = ctx.db.get(PayrollPayment, payment_id)
    salaries = held is not None and held.kind == settlement_books.SALARIES
    if salaries and not ctx.can(web.PAY):
        raise ForbiddenError("You do not have the right to pay salaries.")
    if salaries and returned:
        raise ConflictError(
            "Salaries come back one by one: take back the person's part.",
            code="blocked",
        )
    try:
        if salaries:
            settlement_books.take_back_salaries(ctx, payment_id, day, why, key)
        else:
            settlement_books.take_back_statutory(
                ctx, payment_id, day, why, returned, key
            )
    except _REFUSALS as exc:
        raise ConflictError(str(exc), code="blocked") from exc


def _how(ctx: ListContext) -> list[tuple[str, str]]:
    return [(_RETURNED, "The bank sent it back"), ("mistake", "Noted by mistake")]


ACTIONS = (
    action(
        "take_back",
        T("payroll.action.take_back_payment", "Take back"),
        "payroll.payment.take_back",
        _take_back,
        ask=(
            _field("came_back", "Day", "date"),
            _field("how", "What happened", "select", options=_how),
            _field("why", "Reason", "textarea"),
        ),
    ),
)

__all__ = ["ACTIONS", "ASK", "make", "statutory_only"]
