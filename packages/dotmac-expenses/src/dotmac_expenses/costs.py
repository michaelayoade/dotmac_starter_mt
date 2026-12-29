"""What a claim spent on a project, and the records a claim line may name.

Neither projects nor work orders is imported: their records are read as data,
and a line may name none where they are not installed.

Each amount counts once. This is the one place a claim's money is offered to
``projects.costs``: a module that later turns a claim into a supplier bill or a
salary line leaves that amount out of its own total."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_approvals import KernelPeople
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import installed_datasets
from dotmac_kernel.dataset_query import QueryRefused
from dotmac_kernel.datasets import DatasetQuery, Use, Viewer
from dotmac_kernel.lists import STAFF, ListContext
from sqlalchemy.orm import Session

from dotmac_expenses.contracts import ClaimStatus, InvalidCommand
from dotmac_expenses.models import ExpenseClaim, ExpenseClaimLine

VISIT: Final = "work_orders.visit"
PROJECT: Final = "projects.project"
VEHICLE: Final = "assets.vehicle"
_INSTALLER: Final = "installer"
#: The most records a box offers.
_OFFERED: Final = 500


def _person(actor: str) -> UUID | None:
    try:
        return UUID(actor)
    except ValueError:
        return None


def linkable(
    db: Session,
    tenant_id: UUID,
    code: str,
    *,
    person: UUID,
    ids: tuple[str, ...] = (),
) -> list[tuple[str, str]]:
    """``(id, title)`` of the records of ``code`` that ``person`` may newly
    choose: those they may read, and those they are assigned to (a visit of
    theirs as installer, a vehicle they drive). Empty where the module is not
    installed."""
    data = next((d for d in installed_datasets() if d.code == code), None)
    if data is None or data.key is None:
        return []
    people = KernelPeople(db, tenant_id)

    def holds(right: str) -> bool:
        return people.holds(person, right)

    asked: list[tuple[Viewer, dict[str, str]]] = []
    if holds(data.permission):
        asked.append((Viewer(person, holds, STAFF), {}))
    elif code == VEHICLE:
        # their own car, and nothing else of the register
        asked.append(
            (Viewer(person, lambda _: True, STAFF), {"driver_id": str(person)})
        )
    for shown in data.shown_to:
        if shown.audience == _INSTALLER and holds(shown.read):
            asked.append((Viewer(person, holds, _INSTALLER, db=db), {}))
    found: dict[str, str] = {}
    for viewer, filters in asked:
        try:
            page = data.reader.page(
                db,
                TenantScope(tenant_id),
                DatasetQuery(
                    viewer,
                    tuple(dict.fromkeys((data.key, *data.named_by))),
                    filters,
                    None,
                    _OFFERED,
                    ids=ids,
                    offered=True,
                    road=Use.PICK,
                    chooses_for="expenses",
                ),
            )
        except QueryRefused:  # not theirs to ask this way
            continue
        found.update({str(row[data.key]): data.name_of(row) for row in page.rows})
    return list(found.items())


def named(
    db: Session,
    tenant_id: UUID,
    code: str,
    given: UUID | None,
    *,
    actor: str,
    held: frozenset[UUID] = frozenset(),
) -> UUID | None:
    """``given``, once ``actor`` may choose it. One already on the claim stays."""
    if given is None or given in held:
        return given
    person = _person(actor)
    if person is None or not linkable(
        db, tenant_id, code, person=person, ids=(str(given),)
    ):
        raise InvalidCommand(f"choose a {code.rsplit('.', 1)[1]}")
    return given


class ClaimCosts:
    """An entry of ``projects.costs``: what approved claim lines allow."""

    label: Final = "Expense claims"
    right: Final = "expenses.claims.approve"

    def totals(self, ctx: ListContext, project_id: UUID) -> list[tuple[str, Decimal]]:
        return _approved(ctx, ExpenseClaimLine.project_id == project_id)


class ClaimVehicleCosts:
    """An entry of ``assets.vehicle_costs``."""

    label: Final = "Expense claims"
    right: Final = "expenses.claims.approve"

    def totals(self, ctx: ListContext, vehicle_id: UUID) -> list[tuple[str, Decimal]]:
        return _approved(ctx, ExpenseClaimLine.vehicle_id == vehicle_id)


def _approved(ctx: ListContext, which: Any) -> list[tuple[str, Decimal]]:
    rows = ctx.db.execute(
        sa.select(
            ExpenseClaim.currency_code,
            sa.func.sum(ExpenseClaimLine.approved_amount),
        )
        .join(
            ExpenseClaim,
            sa.and_(
                ExpenseClaim.tenant_id == ExpenseClaimLine.tenant_id,
                ExpenseClaim.id == ExpenseClaimLine.claim_id,
            ),
        )
        .where(
            ExpenseClaimLine.tenant_id == ctx.tenant_id,
            which,
            ExpenseClaim.status == ClaimStatus.APPROVED,
        )
        .group_by(ExpenseClaim.currency_code)
        .order_by(ExpenseClaim.currency_code)
    ).all()
    return [(str(currency), Decimal(total)) for currency, total in rows if total]
