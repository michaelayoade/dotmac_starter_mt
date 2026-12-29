"""What a run is set up on: components, structures, their versions and who is on
which. Their lists and pages come from their definitions (`records`); this is
what each "New" and button runs.

A version that nobody was ever put on is still being written. Once somebody is
on it, it stays as it is: a change is a new version, and people move to it from
a day, so what was paid before is never worked out again."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from dotmac_kernel.dataset_query import computed
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.money import Money, registered_currency
from dotmac_kernel.record_kind import action
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select

from dotmac_payroll import pay, service, web
from dotmac_payroll.contracts import PayComponentInput, PayRuleInput
from dotmac_payroll.loan_form import _people
from dotmac_payroll.models import (
    EmployeePayAssignment,
    PayComponent,
    PayStructure,
    PayStructureRevision,
    PayStructureRule,
)
from dotmac_payroll.records import AgreedAmount

_REFUSALS = (
    pay.Refused,
    service.PayrollNotFound,
    service.PayrollConflict,
    service.PayrollRuleViolation,
)


def _no(words: str) -> ConflictError:
    return ConflictError(words, code="blocked")


def _said(values: Mapping[str, Any], name: str) -> str:
    return str(values.get(name) or "").strip()


def _day(values: Mapping[str, Any], name: str) -> date | None:
    said = _said(values, name)
    try:
        return date.fromisoformat(said) if said else None
    except ValueError:
        raise _no("Say the day.") from None


def _from(values: Mapping[str, Any], name: str) -> date:
    day = _day(values, name)
    if day is None:
        raise _no("Say the day.")
    return day


def _uuid(said: str) -> UUID:
    try:
        return UUID(said)
    except ValueError:
        raise _no("Choose from the list.") from None


def _held(ctx: ListContext, model: Any, record_id: Any, *, lock: bool = False) -> Any:
    query = select(model).where(
        model.tenant_id == ctx.tenant_id, model.id == _uuid(str(record_id))
    )
    row = ctx.db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise _no("It is not there.")
    return row


def _noted(ctx: ListContext, what: str, record_id: UUID) -> None:
    pay._record(
        ctx.db, ctx.tenant_id, UUID(ctx.actor_id), pay.AUDIT_SETUP, what, record_id
    )


# ── the questions ───────────────────────────────────────────────────────────


def _ask(
    name: str, label: str, kind: str = "text", required: bool = True, **how: Any
) -> ActionField:
    return ActionField(
        name, T(f"payroll.field.{name}", label), kind, required=required, **how
    )


def _kinds(ctx: ListContext) -> list[tuple[str, str]]:
    return [
        ("earning", "Earning"),
        ("deduction", "Deduction"),
        ("employer_liability", "Employer pays"),
    ]


def _methods(ctx: ListContext) -> list[tuple[str, str]]:
    return [
        ("input", "Agreed, rate or loans"),
        ("fixed", "Fixed amount"),
        ("percentage", "Percent of components"),
    ]


def _structures(ctx: ListContext) -> list[tuple[str, str]]:
    rows = ctx.db.scalars(
        select(PayStructure)
        .where(PayStructure.tenant_id == ctx.tenant_id, PayStructure.status == "active")
        .order_by(PayStructure.code)
        .limit(500)
    )
    return [(str(row.id), f"{row.code}: {row.name}") for row in rows]


def _components(ctx: ListContext) -> list[tuple[str, str]]:
    rows = ctx.db.scalars(
        select(PayComponent)
        .where(PayComponent.tenant_id == ctx.tenant_id, PayComponent.status == "active")
        .order_by(PayComponent.component_code)
        .limit(500)
    )
    return [(str(row.id), f"{row.component_code}: {row.name}") for row in rows]


def _versions(ctx: ListContext) -> list[tuple[str, str]]:
    rows = ctx.db.execute(
        select(PayStructureRevision, PayStructure.code)
        .join(PayStructure, PayStructure.id == PayStructureRevision.structure_id)
        .where(PayStructureRevision.tenant_id == ctx.tenant_id)
        .order_by(PayStructure.code, PayStructureRevision.version.desc())
        .limit(500)
    ).all()
    return [
        (str(row.id), f"{code} {row.version} from {row.effective_from}")
        for row, code in rows
    ]


COMPONENT_ASK = (
    _ask("new_code", "Code", max_length=80),
    _ask("new_name", "Name", max_length=240),
    _ask("new_kind", "Kind", "select", options=_kinds),
    _ask("expense_account", "Expense account code", required=False, max_length=240),
    _ask("owed_account", "Owed to account code", required=False, max_length=240),
    _ask("owed_to", "Owed to whom", required=False, max_length=240),
)

STRUCTURE_ASK = (
    _ask("new_code", "Code", max_length=80),
    _ask("new_name", "Name", max_length=240),
    _ask("new_currency", "Currency", max_length=3),
)


def _rule_ask(*, required: bool) -> tuple[ActionField, ...]:
    return (
        _ask("component", "Component", "select", required, options=_components),
        _ask("method", "Amount", "select", required, options=_methods),
        _ask(
            "value",
            "Fixed amount or percent",
            "number",
            False,
            value_type="decimal",
        ),
        _ask("bases", "Percent of (component codes)", required=False, max_length=400),
        _ask("order", "Order", "number", False, value_type="integer"),
        _ask("prorates", "Less for part of a period", "checkbox", False),
        _ask("recovery", "Recovered from the person", "checkbox", False),
    )


VERSION_ASK = (
    _ask("of_structure", "Structure", "select", options=_structures),
    _ask("first", "From", "date"),
    _ask("last", "Until", "date", False),
    _ask("net_account", "Net pay account code", required=False, max_length=240),
    # the first version needs one component; a later one starts as the last did
    *_rule_ask(required=False),
    _ask("leave_out", "Leave out components no longer in use", "checkbox", False),
)

ASSIGNMENT_ASK = (
    _ask("worker", "Person", "select", options=_people),
    _ask("version_of", "Structure version", "select", options=_versions),
    _ask("first", "From", "date"),
    _ask("last", "Until", "date", False),
    _ask("their_reference", "Reference", required=False, max_length=240),
)


# ── what "New" runs ─────────────────────────────────────────────────────────


def add_component(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    try:
        row = service.create_pay_component(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=PayComponentInput(
                component_code=_said(values, "new_code"),
                name=_said(values, "new_name"),
                kind=_said(values, "new_kind"),
                expense_account_ref=_said(values, "expense_account") or None,
                liability_account_ref=_said(values, "owed_account") or None,
                liability_destination_ref=_said(values, "owed_to") or None,
            ),
        )
    except _REFUSALS as exc:
        raise _no(str(exc)) from exc
    _noted(ctx, "pay_component", row.id)
    return row.id


def add_structure(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    currency = registered_currency(_said(values, "new_currency").upper())
    if currency is None:
        raise _no("Enter a currency code.")
    try:
        row = service.create_pay_structure(
            ctx.db,
            tenant_id=ctx.tenant_id,
            code=_said(values, "new_code"),
            name=_said(values, "new_name"),
            currency=currency,
        )
    except _REFUSALS as exc:
        raise _no(str(exc)) from exc
    _noted(ctx, "pay_structure", row.id)
    return row.id


def _inputs(
    revision: PayStructureRevision, structure: PayStructure
) -> list[PayRuleInput]:
    """A version's rules as they would be said again, in order."""
    currency = registered_currency(structure.currency_code)
    said = []
    for rule in sorted(revision.rules, key=lambda item: item.sequence):
        fixed = None
        if rule.fixed_amount is not None:
            if currency is None:
                raise _no("The currency of the structure is not known.")
            fixed = Money(rule.fixed_amount, currency)
        said.append(
            PayRuleInput(
                component_id=rule.component_id,
                sequence=rule.sequence,
                calculation_method=rule.calculation_method,
                fixed_amount=fixed,
                rate=rule.rate,
                basis_component_ids=tuple(base.component_id for base in rule.bases),
                prorates=rule.prorates,
                settlement_mode=rule.settlement_mode,
            )
        )
    return said


def with_rule(
    ctx: ListContext,
    structure: PayStructure,
    rules: Sequence[PayRuleInput],
    values: Mapping[str, Any],
) -> list[PayRuleInput]:
    """The rules with the asked component set: in its old place unless an order
    is said, and at the end when it is new."""
    component = _uuid(_said(values, "component"))
    method = _said(values, "method")
    codes = {
        item.component_code: item.id
        for item in ctx.db.scalars(
            select(PayComponent).where(
                PayComponent.tenant_id == ctx.tenant_id,
                PayComponent.status == "active",
            )
        )
    }
    bases = [c.strip() for c in _said(values, "bases").split(",") if c.strip()]
    if unknown := [code for code in bases if code not in codes]:
        raise _no(f"There is no component {unknown[0]}.")
    fixed = rate = None
    if method in ("fixed", "percentage"):
        try:
            value = Decimal(_said(values, "value"))
        except InvalidOperation:
            raise _no("Enter a number.") from None
        if not value.is_finite() or not 0 <= value < Decimal("1e12"):
            raise _no("Enter a number.")
        if method == "fixed":
            currency = registered_currency(structure.currency_code)
            if currency is None:
                raise _no("The currency of the structure is not known.")
            fixed = Money(value, currency)
        else:
            rate = value / 100
    kept = [rule for rule in rules if rule.component_id != component]
    old = next(
        (n for n, rule in enumerate(rules) if rule.component_id == component),
        len(kept),
    )
    order = _said(values, "order")
    if order and not order.isdigit():
        raise _no("The order is a whole number.")
    at = max(int(order) - 1, 0) if order else old
    kept.insert(
        at,
        PayRuleInput(
            component_id=component,
            sequence=1,
            calculation_method=method,
            fixed_amount=fixed,
            rate=rate,
            basis_component_ids=tuple(codes[code] for code in bases),
            prorates=values.get("prorates") in (True, "true", "on"),
            settlement_mode="internal_recovery"
            if values.get("recovery") in (True, "true", "on")
            else "external",
        ),
    )
    return numbered(kept)


def numbered(rules: Sequence[PayRuleInput]) -> list[PayRuleInput]:
    return [replace(rule, sequence=n) for n, rule in enumerate(rules, 1)]


def _latest(ctx: ListContext, structure_id: UUID) -> PayStructureRevision | None:
    return ctx.db.scalar(
        select(PayStructureRevision)
        .where(
            PayStructureRevision.tenant_id == ctx.tenant_id,
            PayStructureRevision.structure_id == structure_id,
        )
        .order_by(PayStructureRevision.version.desc())
        .limit(1)
    )


def add_version(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    structure = _held(ctx, PayStructure, _said(values, "of_structure"), lock=True)
    before = _latest(ctx, structure.id)
    rules = [] if before is None else _inputs(before, structure)
    # a retired component is in no new version, and none goes unsaid
    offered = {key for key, _ in _components(ctx)}
    gone = [r.component_id for r in rules if str(r.component_id) not in offered]
    if gone and values.get("leave_out") not in (True, "true", "on"):
        codes = ctx.db.scalars(
            select(PayComponent.component_code)
            .where(PayComponent.tenant_id == ctx.tenant_id, PayComponent.id.in_(gone))
            .order_by(PayComponent.component_code)
        )
        raise _no(
            f"No longer in use: {', '.join(codes)}. Tick to leave them out of the "
            "new version."
        )
    rules = numbered([r for r in rules if str(r.component_id) in offered])
    if _said(values, "component"):
        rules = with_rule(ctx, structure, rules, values)
    account = _said(values, "net_account") or (
        "" if before is None else before.net_payable_account_ref
    )
    try:
        row = service.publish_pay_structure_revision(
            ctx.db,
            tenant_id=ctx.tenant_id,
            structure_id=structure.id,
            version=(0 if before is None else before.version) + 1,
            effective_from=_from(values, "first"),
            effective_to=_day(values, "last"),
            net_payable_account_ref=account,
            rules=tuple(rules),
            published_by_id=UUID(ctx.actor_id),
            published_at=pay._now(),
        )
    except _REFUSALS as exc:
        raise _no(str(exc)) from exc
    _noted(ctx, "pay_structure_version", row.id)
    return row.id


def _fits(
    ctx: ListContext,
    version: PayStructureRevision,
    first: date,
    last: date | None,
) -> PayStructure:
    """What a salary run would refuse weeks later, refused at the button."""
    structure = _held(ctx, PayStructure, version.structure_id)
    if structure.status != "active":
        raise _no("That structure is no longer in use.")
    if first < version.effective_from:
        raise _no(f"That version starts on {version.effective_from}.")
    until = version.effective_to
    if until is not None and (last is None or last > until):
        raise _no(f"That version ends on {until}.")
    return structure


def add_assignment(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    worker = _said(values, "worker")
    if not _people.named(ctx, [worker]):
        raise _no("Choose a person.")
    version = _held(ctx, PayStructureRevision, _said(values, "version_of"), lock=True)
    _fits(ctx, version, _from(values, "first"), _day(values, "last"))
    try:
        row = service.assign_employee_pay_structure(
            ctx.db,
            tenant_id=ctx.tenant_id,
            employee_ref=worker,
            revision_id=version.id,
            effective_from=_from(values, "first"),
            effective_to=_day(values, "last"),
            source_ref=_said(values, "their_reference") or "entered by staff",
            source_version="1",
        )
    except _REFUSALS as exc:
        raise _no(str(exc)) from exc
    _noted(ctx, "pay_assignment", row.id)
    return row.id


# ── the buttons ─────────────────────────────────────────────────────────────


def _being_written(ctx: ListContext, record_id: str) -> tuple[Any, Any]:
    """The version under its structure's lock, while nobody was put on it."""
    version = _held(ctx, PayStructureRevision, record_id, lock=True)
    structure = _held(ctx, PayStructure, version.structure_id, lock=True)
    if ctx.db.scalar(
        select(EmployeePayAssignment.id)
        .where(
            EmployeePayAssignment.tenant_id == ctx.tenant_id,
            EmployeePayAssignment.revision_id == version.id,
        )
        .limit(1)
    ):
        raise _no("People are on this version: make a new one.")
    return version, structure


def _rewrite(
    ctx: ListContext, version: Any, structure: Any, rules: list[PayRuleInput]
) -> None:
    try:
        pay.refuse_leave_as_base(ctx.db, ctx.tenant_id, rules)
        service.replace_revision_rules(
            ctx.db,
            tenant_id=ctx.tenant_id,
            structure=structure,
            revision=version,
            rules=tuple(rules),
        )
    except _REFUSALS as exc:
        raise _no(str(exc)) from exc
    _noted(ctx, "pay_structure_version", version.id)


def set_component(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    version, structure = _being_written(ctx, record_id)
    _rewrite(
        ctx,
        version,
        structure,
        with_rule(ctx, structure, _inputs(version, structure), values),
    )


def take_out(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    version, structure = _being_written(ctx, record_id)
    gone = _uuid(_said(values, "component"))
    rules = _inputs(version, structure)
    kept = [rule for rule in rules if rule.component_id != gone]
    if len(kept) == len(rules):
        raise _no("That component is not on this version.")
    _rewrite(ctx, version, structure, numbered(kept))


def retire(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    row = _held(ctx, PayComponent, record_id, lock=True)
    try:
        service.retire_pay_component(
            ctx.db, tenant_id=ctx.tenant_id, component_id=row.id
        )
    except _REFUSALS as exc:
        raise _no(str(exc)) from exc
    _noted(ctx, "pay_component", row.id)


def move(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    """From a day, on another version; the days before stay as they were."""
    current = _held(ctx, EmployeePayAssignment, record_id, lock=True)
    day = _from(values, "first")
    if current.status != "active" or day <= current.effective_from:
        raise _no("Choose a current assignment and a day after its start.")
    last = current.effective_to
    if last is not None and day > last:
        raise _no("It ends before that day.")
    if any(
        slip.reversed_at is None
        for slip in pay.overlapping(
            ctx.db, ctx.tenant_id, current.employee_ref, day, date.max
        )
    ):
        raise _no("That day is already on a payslip.")
    version = _held(ctx, PayStructureRevision, _said(values, "version_of"), lock=True)
    structure = _fits(ctx, version, day, last)
    was = _held(ctx, PayStructureRevision, current.revision_id)
    paid_in = _held(ctx, PayStructure, was.structure_id).currency_code
    if structure.currency_code != paid_in:
        raise _no(f"They are paid in {paid_in}: end this one and add a new one.")
    try:
        pay.end_assignment(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=UUID(ctx.actor_id),
            assignment_id=current.id,
            last=day - timedelta(days=1),
        )
        row = service.assign_employee_pay_structure(
            ctx.db,
            tenant_id=ctx.tenant_id,
            employee_ref=current.employee_ref,
            revision_id=version.id,
            effective_from=day,
            effective_to=last,
            source_ref=current.source_ref,
            source_version="1",
        )
    except _REFUSALS as exc:
        raise _no(str(exc)) from exc
    _noted(ctx, "pay_assignment", row.id)


def end(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    row = _held(ctx, EmployeePayAssignment, record_id)
    try:
        pay.end_assignment(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=UUID(ctx.actor_id),
            assignment_id=row.id,
            last=_from(values, "final_day"),
        )
    except _REFUSALS as exc:
        raise _no(str(exc)) from exc


def _button(
    kind: str,
    code: str,
    label: str,
    run: Any,
    ask: Sequence[ActionField] = (),
    **how: Any,
) -> Any:
    return action(
        code,
        T(f"payroll.action.{code}", label),
        f"payroll.{kind}.change",
        run,
        ask=tuple(ask),
        **how,
    )


COMPONENT_ACTIONS = (
    _button(
        "pay_component",
        "retire_component",
        "Retire",
        retire,
        confirm=T(
            "payroll.action.retire_component.effect",
            "No new version can use it.",
        ),
    ),
)

VERSION_ACTIONS = (
    _button(
        "pay_structure_version",
        "set_component",
        "Set a component",
        set_component,
        _rule_ask(required=True),
    ),
    _button(
        "pay_structure_version",
        "take_out_component",
        "Take a component out",
        take_out,
        (_ask("component", "Component", "select", options=_components),),
    ),
)

ASSIGNMENT_ACTIONS = (
    _button(
        "pay_assignment",
        "move_version",
        "Change from a day",
        move,
        (
            _ask("version_of", "Structure version", "select", options=_versions),
            _ask("first", "From", "date"),
        ),
        # ticked on the list: the same version and day for each
        bulk=True,
        confirm=T(
            "payroll.action.move_version.effect",
            "Each is on the version for the whole pay period that holds that day; "
            "pay already worked out stays.",
        ),
    ),
    _button(
        "pay_assignment",
        "end_assignment",
        "End",
        end,
        (_ask("final_day", "Last day", "date"),),
    ),
)


# ── columns ─────────────────────────────────────────────────────────────────


def _structure_of(
    db: Any, scope: Any, ids: Sequence[Any], viewer: Any
) -> dict[Any, str]:
    return dict(
        db.execute(
            select(PayStructureRevision.id, PayStructure.code)
            .join(PayStructure, PayStructure.id == PayStructureRevision.structure_id)
            .where(PayStructureRevision.id.in_(ids))
        ).all()
    )


def _on_version(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    rows = db.execute(
        select(
            EmployeePayAssignment.id, PayStructure.code, PayStructureRevision.version
        )
        .join(
            PayStructureRevision,
            PayStructureRevision.id == EmployeePayAssignment.revision_id,
        )
        .join(PayStructure, PayStructure.id == PayStructureRevision.structure_id)
        .where(EmployeePayAssignment.id.in_(ids))
    ).all()
    return {key: f"{code} {version}" for key, code, version in rows}


def _worker(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    held = dict(
        db.execute(
            select(EmployeePayAssignment.id, EmployeePayAssignment.employee_ref).where(
                EmployeePayAssignment.id.in_(ids)
            )
        ).all()
    )
    wanted: set[UUID] = set()
    for ref in held.values():
        try:
            wanted.add(UUID(ref))
        except ValueError:
            continue
    names = {
        str(key): name
        for key, name in db.execute(
            select(Party.id, Party.display_name).where(Party.id.in_(wanted))
        ).all()
    }
    return {key: names.get(ref, ref) for key, ref in held.items()}


VERSION_COLUMNS = (computed("structure_code", "Structure", _structure_of),)
ASSIGNMENT_COLUMNS = (
    computed("worker_name", "Name", _worker),
    computed("on_version", "Structure version", _on_version),
)


# ── on the record pages ─────────────────────────────────────────────────────


def _rules(
    ctx: ListContext, version_id: UUID, person: str, on: date
) -> list[tuple[UUID, str]]:
    """Each component of a version in words. An amount is said only to whoever
    may see salaries."""
    rows = ctx.db.scalars(
        select(PayStructureRule)
        .where(
            PayStructureRule.tenant_id == ctx.tenant_id,
            PayStructureRule.revision_id == version_id,
        )
        .order_by(PayStructureRule.sequence)
    ).all()
    codes = {
        item.id: item.component_code
        for item in ctx.db.scalars(
            select(PayComponent).where(PayComponent.tenant_id == ctx.tenant_id)
        )
    }
    salaries = ctx.can(web.READ)
    said = []
    for rule in rows:
        if rule.calculation_method == "percentage":
            bases = ", ".join(codes.get(b.component_id, "") for b in rule.bases)
            how = f"{(rule.rate or 0) * 100:f}% of {bases}"
        elif rule.calculation_method == "fixed":
            how = f"{rule.fixed_amount:f}" if salaries else "fixed amount"
        else:
            how = "agreed, rate or loans"
            agreed = (
                _agreed(ctx, person, rule.component_code, on)
                if person and salaries
                else None
            )
            if agreed is not None:
                how = f"{agreed:f} agreed"
        said.append(
            (
                rule.id,
                f"{rule.sequence}. {rule.component_code} {rule.component_name}: {how}",
            )
        )
    return said


def _agreed(ctx: ListContext, person: str, code: str, on: date) -> Decimal | None:
    return ctx.db.scalar(
        select(AgreedAmount.amount)
        .where(
            AgreedAmount.tenant_id == ctx.tenant_id,
            AgreedAmount.employee_ref == person,
            AgreedAmount.component_code == code,
            AgreedAmount.from_day <= on,
        )
        .order_by(AgreedAmount.from_day.desc())
        .limit(1)
    )


def _entries(
    ctx: ListContext, rows: Sequence[tuple[Any, str]], limit: int, offset: int
) -> list[Entry]:
    return [
        Entry(str(key), ctx.now, "", words)
        for key, words in rows[offset : offset + limit]
    ]


def _on_this_version(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    return _entries(
        ctx,
        _rules(ctx, UUID(record_id), "", company_day(ctx.db, ctx.tenant_id, ctx.now)),
        limit,
        offset,
    )


def _what_they_get(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    row = ctx.db.get(EmployeePayAssignment, UUID(record_id))
    if row is None or row.tenant_id != ctx.tenant_id or not ctx.can(web.READ):
        return []
    on = company_day(ctx.db, ctx.tenant_id, ctx.now)
    if row.effective_to is not None:
        on = min(on, row.effective_to)
    on = max(on, row.effective_from)
    return _entries(
        ctx, _rules(ctx, row.revision_id, row.employee_ref, on), limit, offset
    )


def _their_history(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    row = ctx.db.get(EmployeePayAssignment, UUID(record_id))
    if row is None or row.tenant_id != ctx.tenant_id:
        return []
    names = dict(_versions(ctx))
    rows = ctx.db.scalars(
        select(EmployeePayAssignment)
        .where(
            EmployeePayAssignment.tenant_id == ctx.tenant_id,
            EmployeePayAssignment.employee_ref == row.employee_ref,
        )
        .order_by(EmployeePayAssignment.effective_from.desc())
    ).all()
    said = [
        (
            item.id,
            f"{names.get(str(item.revision_id), '')}: {item.effective_from} to "
            f"{item.effective_to or ''}",
        )
        for item in rows
    ]
    return _entries(ctx, said, limit, offset)


def _of_the_structure(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    rows = ctx.db.scalars(
        select(PayStructureRevision)
        .where(
            PayStructureRevision.tenant_id == ctx.tenant_id,
            PayStructureRevision.structure_id == UUID(record_id),
        )
        .order_by(PayStructureRevision.version.desc())
    ).all()
    said = [
        (
            row.id,
            f"{row.version}: {row.effective_from} to {row.effective_to or ''}",
        )
        for row in rows
    ]
    return _entries(ctx, said, limit, offset)


def _section(key: str, label: str, loader: Any, read: str) -> EntriesSection:
    return EntriesSection(
        key, T(f"payroll.section.{key}", label), loader, read=read, page_size=100
    )


STRUCTURE_SECTIONS = (
    _section("versions", "Versions", _of_the_structure, "payroll.pay_structure.read"),
)
VERSION_SECTIONS = (
    _section(
        "components",
        "Components",
        _on_this_version,
        "payroll.pay_structure_version.read",
    ),
)
ASSIGNMENT_SECTIONS = (
    _section("what_they_get", "What they get", _what_they_get, web.READ),
    _section(
        "their_history", "Their history", _their_history, "payroll.pay_assignment.read"
    ),
)

__all__ = [
    "ASSIGNMENT_ACTIONS",
    "ASSIGNMENT_ASK",
    "ASSIGNMENT_COLUMNS",
    "ASSIGNMENT_SECTIONS",
    "COMPONENT_ACTIONS",
    "COMPONENT_ASK",
    "STRUCTURE_ASK",
    "STRUCTURE_SECTIONS",
    "VERSION_ACTIONS",
    "VERSION_ASK",
    "VERSION_COLUMNS",
    "VERSION_SECTIONS",
    "add_assignment",
    "add_component",
    "add_structure",
    "add_version",
    "move",
    "numbered",
    "set_component",
    "take_out",
    "with_rule",
]
