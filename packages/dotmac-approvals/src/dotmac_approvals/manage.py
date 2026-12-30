"""Delegations, process settings and steps, and approval limits: declared once
and drawn by the shared list pages. Every command is the engine's own, which
checks the right again.

Steps are edited on the path taken when no condition matches. Paths with
conditions are kept as they are.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.lists import (
    ActionField,
    ActionKind,
    ActionRefused,
    ActionSpec,
    ListContext,
    ListSpec,
    VersionSpec,
)
from dotmac_kernel.models import Party
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import ColumnCatalogueSpec
from sqlalchemy import func, or_, select
from sqlalchemy.orm import aliased

from dotmac_approvals import delegations, limits, processes
from dotmac_approvals.authority import (
    LimitPeriod,
    load_amount,
    said_amount,
    typed_amount,
)
from dotmac_approvals.contracts import ApprovalError
from dotmac_approvals.inbox import person_names
from dotmac_approvals.lists import (
    READ,
    ComputedReader,
    PagedReader,
    _declarations,
    _me,
    _people,
    _uuid,
    column,
    holder_options,
    may_be_chosen,
    person_options,
    searched,
    who_of,
)
from dotmac_approvals.models import ApprovalDelegation, AuthorityLimit
from dotmac_approvals.process_contracts import (
    MANAGE_DELEGATIONS_PERMISSION,
    MANAGE_LIMITS_PERMISSION,
    MANAGE_SETTINGS_PERMISSION,
    PROCESS_SETTING_TEXT,
    PUBLISH_PERMISSION,
    Definition,
    ProcessDeclaration,
    Step,
    StepKind,
    Who,
    WhoKind,
)

PROCESS_READ: Final = "approvals.process.read"
DELEGATIONS: Final = "approvals.delegations"
PROCESSES: Final = "approvals.processes"
LIMITS: Final = "approvals.limits"

_REFUSED = T("approvals.refused.change", "This cannot be saved")


def _refused(error: Exception) -> ActionRefused:
    return ActionRefused(_REFUSED)


# ── Delegations ─────────────────────────────────────────────────────────────


class DelegationReader(PagedReader):
    """A person's own delegations; all of them with the delegation right."""

    #: Looked up by the page, or the manager is asked and answered "no" (D-1454).
    permissions = frozenset({MANAGE_DELEGATIONS_PERMISSION})

    def _mine(self, ctx: ListContext, statement: Any) -> Any:
        statement = statement.where(ApprovalDelegation.tenant_id == ctx.tenant_id)
        if not ctx.can(MANAGE_DELEGATIONS_PERMISSION):
            statement = statement.where(ApprovalDelegation.from_person == _me(ctx))
        return statement

    def window(
        self, ctx: ListContext, query: Any, *, offset: int, limit: int
    ) -> tuple[list[dict[str, Any]], int]:
        giver, taker = aliased(Party), aliased(Party)
        statement = self._mine(
            ctx,
            select(ApprovalDelegation)
            .join(giver, giver.id == ApprovalDelegation.from_person)
            .join(taker, taker.id == ApprovalDelegation.to_person),
        )
        needle = (query.search or "").strip()
        if needle:
            statement = statement.where(
                or_(
                    giver.display_name.icontains(needle, autoescape=True),
                    taker.display_name.icontains(needle, autoescape=True),
                )
            )
        total = ctx.db.scalar(select(func.count()).select_from(statement.subquery()))
        order = {
            "from": giver.display_name,
            "to": taker.display_name,
            "ends_on": ApprovalDelegation.ends_on,
        }.get(query.sort_by, ApprovalDelegation.starts_on)
        found = ctx.db.scalars(
            statement.order_by(
                order.desc() if query.sort_dir == "desc" else order.asc(),
                ApprovalDelegation.id,
            )
            .offset(offset)
            .limit(limit)
        ).all()
        return self._build(ctx, found), total or 0

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        wanted = [u for u in (_uuid(raw) for raw in ids) if u is not None]
        found = ctx.db.scalars(
            self._mine(ctx, select(ApprovalDelegation)).where(
                ApprovalDelegation.id.in_(wanted)
            )
        ).all()
        return {row["id"]: row for row in self._build(ctx, found)}

    def _build(self, ctx: ListContext, found: Sequence[Any]) -> list[dict[str, Any]]:
        names = person_names(
            ctx.db,
            tenant_id=ctx.tenant_id,
            ids={p for row in found for p in (row.from_person, row.to_person)},
        )
        return [
            {
                "id": str(row.id),
                "from": names.get(row.from_person, ""),
                "to": names.get(row.to_person, ""),
                "starts_on": row.starts_on,
                "ends_on": row.ends_on,
                "ended": row.revoked_at is not None,
                "state": {"label": "Ended", "tone": "neutral"}
                if row.revoked_at is not None
                else {"label": "Recorded", "tone": "info"},
            }
            for row in found
        ]


def _read_delegation_version(ctx: ListContext, record_id: str) -> str | None:
    delegation_id = _uuid(record_id)
    if delegation_id is None:
        return None
    row = ctx.db.execute(
        select(ApprovalDelegation.revoked_at)
        .where(
            ApprovalDelegation.tenant_id == ctx.tenant_id,
            ApprovalDelegation.id == delegation_id,
        )
        .with_for_update()
    ).one_or_none()
    return None if row is None else str(row[0] is not None)


def _other_people(ctx: ListContext) -> list[tuple[str, str]]:
    return [(p, name) for p, name in person_options(ctx) if p != ctx.actor_id]


_BAD_DELEGATION = T(
    "approvals.refused.new_delegation",
    "Choose another person and an end date that is not before the start",
)


def _add_delegation(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any = None
) -> str:
    """A person records their own; nobody else's from this form."""
    try:
        if not may_be_chosen(ctx, UUID(values["to_person"])):
            raise ActionRefused(_BAD_DELEGATION)
        made = delegations.create_delegation(
            ctx.db,
            tenant_id=ctx.tenant_id,
            created_by=_me(ctx),
            from_person=_me(ctx),
            to_person=UUID(values["to_person"]),
            starts_on=date.fromisoformat(values["starts_on"]),
            ends_on=date.fromisoformat(values["ends_on"]),
            permissions=_people(ctx),
        )
    except (ApprovalError, ValueError, KeyError) as error:
        raise ActionRefused(_BAD_DELEGATION) from error
    return str(made.id)


def _end_delegation(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    delegation_id = _uuid(record_id)
    if delegation_id is None:
        raise ActionRefused(_REFUSED)
    try:
        delegations.revoke_delegation(
            ctx.db,
            tenant_id=ctx.tenant_id,
            delegation_id=delegation_id,
            revoked_by=_me(ctx),
            permissions=_people(ctx),
        )
    except ApprovalError as error:
        raise _refused(error) from error


DELEGATION_CATALOGUE = ColumnCatalogueSpec(
    DELEGATIONS,
    (
        column("from", "From", sortable=True, priority=1),
        column("to", "To", sortable=True, priority=1),
        column("starts_on", "Starts", "date", sortable=True),
        column("ends_on", "Ends", "date", sortable=True),
        column("state", "Status", "status"),
    ),
    default_sort="starts_on",
    default_direction="desc",
    page_size=25,
    page_sizes=(10, 25, 50, 100),
)

DELEGATION_LIST = ListSpec(
    code=DELEGATIONS,
    title=T("approvals.list.delegations", "Delegations"),
    route="approvals_delegations",
    read=READ,
    columns=DELEGATIONS,
    reader=DelegationReader(),
    version=VersionSpec(
        of=lambda row: str(row["ended"]), read=_read_delegation_version
    ),
    actions=(
        ActionSpec(
            "delegate",
            T("approvals.action.delegate", "New delegation"),
            READ,
            _add_delegation,
            on="list",
            fields=(
                ActionField(
                    "to_person",
                    T("approvals.field.to_person", "To"),
                    "select",
                    required=True,
                    options=_other_people,
                ),
                ActionField(
                    "starts_on",
                    T("approvals.field.starts_on", "Starts"),
                    "date",
                    required=True,
                ),
                ActionField(
                    "ends_on",
                    T("approvals.field.ends_on", "Ends"),
                    "date",
                    required=True,
                ),
            ),
            refusals=(_BAD_DELEGATION,),
        ),
        ActionSpec(
            "end",
            T("approvals.action.end", "End"),
            READ,
            _end_delegation,
            tone="negative",
            confirm=T("approvals.action.end.effect", "The delegation ends now."),
            applies_to=lambda record: not record["ended"],
            unavailable=T("approvals.action.end.unavailable", "Already ended"),
            refusals=(_REFUSED,),
            how=ActionKind.CHANGE,
        ),
    ),
)


# ── Processes: settings and steps ───────────────────────────────────────────

_SWITCHES = (
    "approval_required",
    "allow_own_approval",
    "allow_repeat_approver",
    "require_approver_limit",
)
_YES_NO = (
    ("yes", T("approvals.yes", "Yes")),
    ("no", T("approvals.no", "No")),
)


def _steps_text(ctx: ListContext, definition: Definition) -> str:
    people = {
        UUID(who.ref)
        for step in definition.otherwise
        for who in step.who
        if who.kind is WhoKind.PERSON
    }
    names = person_names(ctx.db, tenant_id=ctx.tenant_id, ids=people)

    def said(who: Who) -> str:
        if who.kind is WhoKind.PERSON:
            return names.get(UUID(who.ref), who.ref)
        return who.ref or str(who.kind).replace("_", " ")

    return "; ".join(
        f"{number}. {step.label} ({', '.join(said(who) for who in step.who)})"
        for number, step in enumerate(definition.otherwise, start=1)
    )


class ProcessReader(ComputedReader):
    def all_rows(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        rows = [self.row(ctx, d) for d in _declarations().values()]
        return searched(query, rows, "name")

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        declarations = _declarations()
        return {
            code: self.row(ctx, declarations[code])
            for code in ids
            if code in declarations
        }

    def row(self, ctx: ListContext, declaration: ProcessDeclaration) -> dict[str, Any]:
        settings = processes.get_settings(
            ctx.db, tenant_id=ctx.tenant_id, declaration=declaration
        )
        number, current = processes.get_definition(
            ctx.db, tenant_id=ctx.tenant_id, declaration=declaration
        )
        draft = processes.get_draft(
            ctx.db, tenant_id=ctx.tenant_id, declaration=declaration
        )
        switches = {name: getattr(settings, name) for name in _SWITCHES}
        return {
            "id": declaration.code,
            "name": declaration.title or declaration.code,
            **{name: "Yes" if value else "No" for name, value in switches.items()},
            "switches": switches,
            "published": number or 0,
            "steps": _steps_text(ctx, current),
            "draft": "" if draft is None else _steps_text(ctx, draft) or "(empty)",
            "has_draft": draft is not None,
        }


def _process_version(row: Mapping[str, Any]) -> str:
    switches = "".join("1" if row["switches"][n] else "0" for n in _SWITCHES)
    return f"{switches}|{row['published']}|{int(row['has_draft'])}|{row['draft']}"


def _read_process_version(ctx: ListContext, code: str) -> str | None:
    declaration = _declarations().get(code)
    if declaration is None:
        return None
    # The stored rows, where there are any, are held until the change is made.
    processes._setting_row(ctx.db, ctx.tenant_id, code, lock=True)
    processes._draft(ctx.db, ctx.tenant_id, code)
    return _process_version(ProcessReader().row(ctx, declaration))


def _declared(code: str) -> ProcessDeclaration:
    declaration = _declarations().get(code)
    if declaration is None:
        raise ActionRefused(_REFUSED)
    return declaration


def _save_settings(
    ctx: ListContext, code: str, values: Mapping[str, str], expected: Any
) -> None:
    declaration = _declared(code)
    current = processes.get_settings(
        ctx.db, tenant_id=ctx.tenant_id, declaration=declaration
    )
    try:
        processes.set_settings(
            ctx.db,
            tenant_id=ctx.tenant_id,
            declaration=declaration,
            settings=replace(
                current, **{name: values[name] == "yes" for name in _SWITCHES}
            ),
            changed_by=_me(ctx),
            people=_people(ctx),
        )
    except (ApprovalError, KeyError) as error:
        raise _refused(error) from error


def _edited(ctx: ListContext, declaration: ProcessDeclaration) -> Definition:
    """The draft, or what new items start on now."""
    draft = processes.get_draft(
        ctx.db, tenant_id=ctx.tenant_id, declaration=declaration
    )
    if draft is not None:
        return draft
    return processes.get_definition(
        ctx.db, tenant_id=ctx.tenant_id, declaration=declaration
    )[1]


def _save(
    ctx: ListContext, declaration: ProcessDeclaration, definition: Definition
) -> None:
    try:
        processes.save_draft(
            ctx.db,
            tenant_id=ctx.tenant_id,
            declaration=declaration,
            definition=definition,
            saved_by=_me(ctx),
            people=_people(ctx),
        )
    except ApprovalError as error:
        raise _refused(error) from error


def _approver_options(ctx: ListContext) -> list[tuple[str, str]]:
    return [
        (f"{WhoKind.LINE_MANAGER}:", "Line manager"),
        *holder_options(ctx),
    ]


def _add_step(
    ctx: ListContext, code: str, values: Mapping[str, str], expected: Any
) -> None:
    declaration = _declared(code)
    definition = _edited(ctx, declaration)
    try:
        due = (values.get("due_in_days") or "").strip()
        step = Step(
            StepKind(values["kind"]),
            values["label"].strip(),
            (who_of(values["approver"]),),
            how_many=int(values.get("how_many") or 1),
            due_in_days=int(due) if due else None,
        )
    except (KeyError, ValueError) as error:
        raise _refused(error) from error
    _save(
        ctx,
        declaration,
        replace(definition, otherwise=(*definition.otherwise, step)),
    )


def _remove_step(
    ctx: ListContext, code: str, values: Mapping[str, str], expected: Any
) -> None:
    declaration = _declared(code)
    definition = _edited(ctx, declaration)
    try:
        number = int(values["position"])
    except (KeyError, ValueError) as error:
        raise _refused(error) from error
    if not 1 <= number <= len(definition.otherwise):
        raise ActionRefused(_REFUSED)
    kept = definition.otherwise[: number - 1] + definition.otherwise[number:]
    _save(ctx, declaration, replace(definition, otherwise=kept))


def _publish(
    ctx: ListContext, code: str, values: Mapping[str, str], expected: Any
) -> None:
    try:
        processes.publish_definition(
            ctx.db,
            tenant_id=ctx.tenant_id,
            declaration=_declared(code),
            published_by=_me(ctx),
            people=_people(ctx),
        )
    except ApprovalError as error:
        raise _refused(error) from error


def _discard(
    ctx: ListContext, code: str, values: Mapping[str, str], expected: Any
) -> None:
    try:
        processes.discard_draft(
            ctx.db,
            tenant_id=ctx.tenant_id,
            declaration=_declared(code),
            discarded_by=_me(ctx),
            people=_people(ctx),
        )
    except ApprovalError as error:
        raise _refused(error) from error


def _has_draft(record: Mapping[str, Any]) -> bool:
    return bool(record["has_draft"])


PROCESS_CATALOGUE = ColumnCatalogueSpec(
    PROCESSES,
    (
        column("name", "Process", sortable=True, priority=1),
        *(column(name, PROCESS_SETTING_TEXT[name][0]) for name in _SWITCHES),
        column("steps", "Steps", priority=1),
        column("draft", "Draft"),
    ),
    default_sort="name",
    default_direction="asc",
    page_size=25,
    page_sizes=(10, 25, 50, 100),
)

PROCESS_LIST = ListSpec(
    code=PROCESSES,
    title=T("approvals.list.processes", "Approval processes"),
    route="approvals_processes",
    read=PROCESS_READ,
    columns=PROCESSES,
    reader=ProcessReader(),
    version=VersionSpec(of=_process_version, read=_read_process_version),
    actions=(
        ActionSpec(
            "settings",
            T("approvals.action.settings", "Settings"),
            MANAGE_SETTINGS_PERMISSION,
            _save_settings,
            fields=tuple(
                ActionField(
                    name,
                    T(f"approvals.col.{name}", PROCESS_SETTING_TEXT[name][0]),
                    "select",
                    required=True,
                    options=_YES_NO,
                )
                for name in _SWITCHES
            ),
            initial=lambda ctx, record: {
                name: "yes" if record["switches"][name] else "no" for name in _SWITCHES
            },
            refusals=(_REFUSED,),
            how=ActionKind.CHANGE,
        ),
        ActionSpec(
            "add_step",
            T("approvals.action.add_step", "Add step"),
            PUBLISH_PERMISSION,
            _add_step,
            fields=(
                ActionField(
                    "kind",
                    T("approvals.field.kind", "Kind"),
                    "select",
                    required=True,
                    options=(
                        (
                            str(StepKind.APPROVAL),
                            T("approvals.kind.approval", "Approval"),
                        ),
                        (str(StepKind.TASK), T("approvals.kind.task", "Task")),
                    ),
                ),
                ActionField(
                    "label",
                    T("approvals.field.label", "Name"),
                    "text",
                    required=True,
                    max_length=200,
                ),
                ActionField(
                    "approver",
                    T("approvals.field.approver", "Who"),
                    "select",
                    required=True,
                    options=_approver_options,
                ),
                ActionField(
                    "how_many",
                    T("approvals.field.how_many", "How many"),
                    "number",
                    min_value=1,
                    default="1",
                ),
                ActionField(
                    "due_in_days",
                    T("approvals.field.due_in_days", "Due in days"),
                    "number",
                    min_value=0,
                ),
            ),
            refusals=(_REFUSED,),
            how=ActionKind.CHANGE,
        ),
        ActionSpec(
            "remove_step",
            T("approvals.action.remove_step", "Remove step"),
            PUBLISH_PERMISSION,
            _remove_step,
            fields=(
                ActionField(
                    "position",
                    T("approvals.field.position", "Step number"),
                    "number",
                    required=True,
                    min_value=1,
                ),
            ),
            refusals=(_REFUSED,),
            how=ActionKind.CHANGE,
        ),
        ActionSpec(
            "publish",
            T("approvals.action.publish", "Publish"),
            PUBLISH_PERMISSION,
            _publish,
            confirm=T(
                "approvals.action.publish.effect",
                "New requests follow the draft steps.",
            ),
            applies_to=_has_draft,
            unavailable=T("approvals.action.publish.unavailable", "No draft"),
            refusals=(_REFUSED,),
            how=ActionKind.CHANGE,
        ),
        ActionSpec(
            "discard",
            T("approvals.action.discard", "Discard draft"),
            PUBLISH_PERMISSION,
            _discard,
            tone="negative",
            confirm=T("approvals.action.discard.effect", "The draft is removed."),
            applies_to=_has_draft,
            unavailable=T("approvals.action.discard.unavailable", "No draft"),
            refusals=(_REFUSED,),
            how=ActionKind.CHANGE,
        ),
    ),
)


# ── Limits ──────────────────────────────────────────────────────────────────


class LimitReader(PagedReader):
    def _scoped(self, ctx: ListContext) -> Any:
        return select(AuthorityLimit).where(
            AuthorityLimit.tenant_id == ctx.tenant_id,
            AuthorityLimit.process_code.in_(list(_declarations())),
        )

    def window(
        self, ctx: ListContext, query: Any, *, offset: int, limit: int
    ) -> tuple[list[dict[str, Any]], int]:
        statement = self._scoped(ctx)
        needle = (query.search or "").strip()
        if needle:
            people = select(Party.id).where(
                Party.tenant_id == ctx.tenant_id,
                Party.display_name.icontains(needle, autoescape=True),
            )
            matched = [str(p) for p in ctx.db.scalars(people.limit(500))]
            statement = statement.where(
                or_(
                    AuthorityLimit.holder_ref.icontains(needle, autoescape=True),
                    AuthorityLimit.holder_ref.in_(matched),
                )
            )
        total = ctx.db.scalar(select(func.count()).select_from(statement.subquery()))
        order = {
            "holder": AuthorityLimit.holder_ref,
            "period": AuthorityLimit.period,
        }.get(query.sort_by, AuthorityLimit.process_code)
        found = ctx.db.scalars(
            statement.order_by(
                order.desc() if query.sort_dir == "desc" else order.asc(),
                AuthorityLimit.id,
            )
            .offset(offset)
            .limit(limit)
        ).all()
        return self._build(ctx, found), total or 0

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        wanted = [u for u in (_uuid(raw) for raw in ids) if u is not None]
        found = ctx.db.scalars(
            self._scoped(ctx).where(AuthorityLimit.id.in_(wanted))
        ).all()
        return {row["id"]: row for row in self._build(ctx, found)}

    def _build(self, ctx: ListContext, found: Sequence[Any]) -> list[dict[str, Any]]:
        declarations = _declarations()
        names = person_names(
            ctx.db,
            tenant_id=ctx.tenant_id,
            ids={UUID(r.holder_ref) for r in found if r.holder_kind == "person"},
        )
        return [
            {
                "id": str(row.id),
                "process": declarations[row.process_code].title or row.process_code,
                "holder": names.get(UUID(row.holder_ref), row.holder_ref)
                if row.holder_kind == "person"
                else row.holder_ref,
                "period": row.period,
                "limit": said_amount(load_amount(row.limit_value)),
                "stored": str(row.limit_value),
            }
            for row in found
        ]


def _read_limit_version(ctx: ListContext, record_id: str) -> str | None:
    limit_id = _uuid(record_id)
    if limit_id is None:
        return None
    row = ctx.db.execute(
        select(AuthorityLimit.limit_value)
        .where(
            AuthorityLimit.tenant_id == ctx.tenant_id,
            AuthorityLimit.id == limit_id,
        )
        .with_for_update()
    ).one_or_none()
    return None if row is None else str(row[0])


def _limited_processes(ctx: ListContext) -> list[tuple[str, str]]:
    return [
        (code, declaration.title or code)
        for code, declaration in _declarations().items()
        if declaration.limited_fact is not None
    ]


def _set_limit(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any = None
) -> None:
    declaration = _declared(values.get("process", ""))
    try:
        limits.set_authority_limit(
            ctx.db,
            tenant_id=ctx.tenant_id,
            declaration=declaration,
            holder=who_of(values["holder"]),
            period=LimitPeriod(values["period"]),
            amount=typed_amount(values["limit"], values["code"]),
            set_by=_me(ctx),
            people=_people(ctx),
        )
    except (ApprovalError, KeyError, ValueError) as error:
        raise _refused(error) from error


def _remove_limit(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    limit_id = _uuid(record_id)
    row = ctx.db.scalars(
        select(AuthorityLimit).where(
            AuthorityLimit.tenant_id == ctx.tenant_id,
            AuthorityLimit.id == limit_id,
        )
    ).one_or_none()
    if row is None:
        raise ActionRefused(_REFUSED)
    try:
        limits.remove_authority_limit(
            ctx.db,
            tenant_id=ctx.tenant_id,
            declaration=_declared(row.process_code),
            holder=Who(WhoKind(row.holder_kind), row.holder_ref),
            period=LimitPeriod(row.period),
            currency_code=row.currency_code,
            removed_by=_me(ctx),
            people=_people(ctx),
        )
    except ApprovalError as error:
        raise _refused(error) from error


LIMIT_CATALOGUE = ColumnCatalogueSpec(
    LIMITS,
    (
        column("process", "Process", sortable=True, priority=1),
        column("holder", "Person or role", sortable=True, priority=1),
        column("period", "Per", sortable=True),
        column("limit", "Limit", priority=1),
    ),
    default_sort="process",
    default_direction="asc",
    page_size=25,
    page_sizes=(10, 25, 50, 100),
)

LIMIT_LIST = ListSpec(
    code=LIMITS,
    title=T("approvals.list.limits", "Approval limits"),
    route="approvals_limits",
    read=MANAGE_LIMITS_PERMISSION,
    columns=LIMITS,
    reader=LimitReader(),
    version=VersionSpec(of=lambda row: row["stored"], read=_read_limit_version),
    actions=(
        ActionSpec(
            "set_limit",
            T("approvals.action.set_limit", "Set limit"),
            MANAGE_LIMITS_PERMISSION,
            _set_limit,
            on="list",
            fields=(
                ActionField(
                    "process",
                    T("approvals.col.process", "Process"),
                    "select",
                    required=True,
                    options=_limited_processes,
                ),
                ActionField(
                    "holder",
                    T("approvals.col.holder", "Person or role"),
                    "select",
                    required=True,
                    options=holder_options,
                ),
                ActionField(
                    "period",
                    T("approvals.col.period", "Per"),
                    "select",
                    required=True,
                    options=tuple(
                        (
                            str(p),
                            T(f"approvals.period.{p}", str(p).capitalize()),
                        )
                        for p in LimitPeriod
                    ),
                ),
                ActionField(
                    "limit",
                    T("approvals.col.limit", "Limit"),
                    "text",
                    required=True,
                    max_length=30,
                ),
                ActionField(
                    "code",
                    T("approvals.field.code", "Three-letter code"),
                    "text",
                    required=True,
                    max_length=3,
                ),
            ),
            refusals=(_REFUSED,),
        ),
        ActionSpec(
            "remove",
            T("approvals.action.remove_limit", "Remove"),
            MANAGE_LIMITS_PERMISSION,
            _remove_limit,
            tone="negative",
            confirm=T("approvals.action.remove_limit.effect", "The limit is removed."),
            refusals=(_REFUSED,),
            how=ActionKind.CHANGE,
        ),
    ),
)

MANAGE_LISTS = (DELEGATION_LIST, PROCESS_LIST, LIMIT_LIST)
MANAGE_CATALOGUES = (DELEGATION_CATALOGUE, PROCESS_CATALOGUE, LIMIT_CATALOGUE)

__all__ = ["MANAGE_CATALOGUES", "MANAGE_LISTS", "PROCESS_READ"]
