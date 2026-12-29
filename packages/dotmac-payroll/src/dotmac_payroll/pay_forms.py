"""Agreed pay and a salary account made by staff: the person, and the pay
component, are chosen from a list, never typed. A payslip looks both up by
what is kept here, so a typed name would mean no payslip."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select

from dotmac_payroll.loan_form import _People
from dotmac_payroll.models import PayComponent
from dotmac_payroll.ports import LEAVERS
from dotmac_payroll.records import AgreedAmount, PayAccount


class _Payees(_People):
    """Wider than who a loan is offered to: pay is set up before the first day
    and may still be due after the last."""

    def _rows(
        self, ctx: ListContext, *where: Any, limit: int = _People._FIRST
    ) -> list[tuple[str, str]]:
        for source in active_contributions(LEAVERS):
            if source.payable is None:  # type: ignore[attr-defined]
                continue
            found = select(Party.id, Party.display_name).where(
                Party.tenant_id == ctx.tenant_id,
                Party.id.in_(source.payable(ctx.db, ctx.tenant_id)),  # type: ignore[attr-defined]
                *where,
            )
            rows = ctx.db.execute(
                found.order_by(Party.display_name, Party.id).limit(limit)
            )
            return [(str(row[0]), row[1]) for row in rows]
        return super()._rows(ctx, *where, limit=limit)


_payees = _Payees()


def _components(ctx: ListContext) -> list[tuple[str, str]]:
    rows = ctx.db.execute(
        select(PayComponent.component_code, PayComponent.name)
        .where(
            PayComponent.tenant_id == ctx.tenant_id,
            PayComponent.status == "active",
        )
        .order_by(PayComponent.component_code)
    ).all()
    return list({code: (code, f"{code} {name}") for code, name in rows}.values())


def _ask(name: str, label: str, options: Any) -> ActionField:
    return ActionField(
        name,
        T(f"payroll.field.{name}", label),
        "select",
        required=True,
        options=options,
    )


PERSON = _ask("paid_person", "Person", _payees)
AGREEMENT_ASK = (PERSON, _ask("pay_component", "Component", _components))
ACCOUNT_ASK = (PERSON,)


def _person(ctx: ListContext, values: dict[str, Any]) -> str:
    said = str(values.pop("paid_person", "") or "")
    if not _payees.named(ctx, [said]):
        raise ConflictError("Choose the person from the list.", code="blocked")
    return str(UUID(said))


def make_agreement(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    values = dict(values)
    person = _person(ctx, values)
    component = str(values.pop("pay_component", "") or "")
    if component not in dict(_components(ctx)):
        raise ConflictError("Choose the component from the list.", code="blocked")
    ctx.db.add(
        AgreedAmount(
            id=record_id,
            tenant_id=ctx.tenant_id,
            employee_ref=person,
            component_code=component,
            **values,
        )
    )
    return record_id


def make_account(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    values = dict(values)
    person = _person(ctx, values)
    ctx.db.add(
        PayAccount(id=record_id, tenant_id=ctx.tenant_id, employee_ref=person, **values)
    )
    return record_id


def _names(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    held = dict(
        db.execute(
            select(AgreedAmount.id, AgreedAmount.employee_ref).where(
                AgreedAmount.tenant_id == scope.tenant_id, AgreedAmount.id.in_(ids)
            )
        ).all()
    )
    people: dict[Any, UUID] = {}
    for key, ref in held.items():
        try:
            people[key] = UUID(ref)
        except ValueError:
            continue
    named = dict(
        db.execute(
            select(Party.id, Party.display_name).where(
                Party.tenant_id == scope.tenant_id, Party.id.in_(set(people.values()))
            )
        ).all()
    )
    # a row saved with a typed name shows that name: it pays nobody
    return {key: named.get(people.get(key), ref) for key, ref in held.items()}


NAME = computed("person_name", "Name", _names)
