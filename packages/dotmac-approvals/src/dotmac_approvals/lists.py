"""The approvals items, declared once and drawn by the shared list and record
pages: what concerns a person, one item, and what a run manager oversees.
Delegations, processes and limits are in ``manage``.

Every rule is the engine's. A decision goes to the owning module's registered
``decide`` (which votes here and then acts), so this module never acts on an
item and there is one road to a vote.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import role_rights
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype_resource import private_words
from dotmac_kernel.lists import (
    ActionField,
    ActionKind,
    ActionRefused,
    ActionSpec,
    FilterSpec,
    LineRow,
    ListContext,
    ListSpec,
    RecordChanged,
    TabSpec,
    VersionSpec,
)
from dotmac_kernel.models import Party, Role
from dotmac_kernel.page_addresses import page_of
from dotmac_kernel.records import EntriesSection, Entry, RecordSpec
from dotmac_kernel.waiting import (
    MenuCount,
    ProcessRoad,
    WaitingKind,
    install_menu_count,
    install_process_road,
    waiting_kinds,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from sqlalchemy import select

from dotmac_approvals import inbox, processes, put_aside, registry
from dotmac_approvals.authority import load_amount, said_amount
from dotmac_approvals.contracts import (
    ApprovalError,
    DecisionAction,
    DelegationRefused,
    DuplicateDecision,
    NotEligible,
    OlderVersion,
    ReasonRequired,
    SelfApprovalRefused,
)
from dotmac_approvals.grants import KernelPeople
from dotmac_approvals.models import ProcessRun, ProcessRunStep
from dotmac_approvals.process_contracts import (
    MANAGE_RUNS_PERMISSION,
    ProcessDeclaration,
    RunNotFound,
    RunState,
    Shown,
    StepKind,
    StepState,
    WaitingItem,
    Who,
    WhoKind,
)

READ: Final = "approvals.item.read"
ITEMS: Final = "approvals.items"
RUNS: Final = "approvals.runs"
FACTS: Final = "approvals.item"
ITEM_KIND: Final = "approval_item"
#: The most people or roles a box offers.
_OFFERED: Final = 500


def _people(ctx: ListContext) -> KernelPeople:
    return KernelPeople(ctx.db, ctx.tenant_id)


def _me(ctx: ListContext) -> UUID:
    return UUID(ctx.actor_id)


def _uuid(raw: object) -> UUID | None:
    try:
        return UUID(str(raw))
    except ValueError:
        return None


def _declarations() -> dict[str, ProcessDeclaration]:
    return {
        code: process.declaration
        for code, process in registry.registered_processes().items()
    }


def _waiting(ctx: ListContext) -> dict[UUID, WaitingItem]:
    return {
        item.run_id: item
        for item in processes.waiting_for(
            ctx.db,
            tenant_id=ctx.tenant_id,
            person_id=_me(ctx),
            declarations=_declarations(),
            people=_people(ctx),
        )
    }


def _sorted_page(query: Any, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def value(row: Mapping[str, Any], key: str) -> tuple[bool, str]:
        found = row.get(key)
        if isinstance(found, Mapping):
            found = found.get("label")
        return (found is None, "" if found is None else str(found).casefold())

    page, _meta = query.page_of(rows, value)
    return page


def searched(
    query: Any, rows: list[dict[str, Any]], *keys: str
) -> list[dict[str, Any]]:
    needle = (query.search or "").strip().casefold()
    if not needle:
        return rows

    def text(value: Any) -> str:
        if isinstance(value, Mapping):
            value = value.get("label")
        return str(value or "").casefold()

    return [row for row in rows if any(needle in text(row.get(k)) for k in keys)]


class PagedReader:
    """A reader over rows already limited to what the person may see. It reads
    one page; subclasses say how."""

    def window(
        self, ctx: ListContext, query: Any, *, offset: int, limit: int
    ) -> tuple[list[dict[str, Any]], int]:
        """``limit`` rows from ``offset`` and how many there are."""
        raise NotImplementedError

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return self.window(ctx, query, offset=query.offset, limit=query.per_page)[0]

    def count(self, ctx: ListContext, query: Any) -> int:
        return self.window(ctx, query, offset=0, limit=0)[1]

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return [row["id"] for row in self.rows(ctx, query, limit=limit)]

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[dict[str, Any]]:
        return self.window(ctx, query, offset=0, limit=limit)[0]


class ComputedReader(PagedReader):
    """Rows that are worked out, not stored: all are worked out, then paged."""

    def all_rows(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        raise NotImplementedError

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return _sorted_page(query, self.all_rows(ctx, query))

    def count(self, ctx: ListContext, query: Any) -> int:
        return len(self.all_rows(ctx, query))

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[dict[str, Any]]:
        return self.all_rows(ctx, query)[:limit]


# ── Items ───────────────────────────────────────────────────────────────────

_STATES = {
    "open": ("Waiting", "info"),
    "completed": ("Approved", "positive"),
    "rejected": ("Refused", "negative"),
    "sent_back": ("Sent back", "warning"),
    "cancelled": ("Cancelled", "neutral"),
}


def _status(state: str) -> dict[str, str]:
    label, tone = _STATES.get(state, (state, "neutral"))
    return {"label": label, "tone": tone}


def _stored_text(value: object) -> str:
    """An amount as it was stored with the item, in words."""
    if value is None:
        return ""
    if isinstance(value, Mapping):
        return " ".join(str(part) for part in value.values())
    return str(value)


def _amount_text(stored: object) -> str:
    if stored is None:
        return ""
    try:
        return said_amount(load_amount(stored))
    except ApprovalError:
        return _stored_text(stored)


def _can_cancel(ctx: ListContext, run: ProcessRun) -> bool:
    process = registry.registered_processes().get(run.process_code)
    if process is None or process.cancel is None:
        return False
    unused = run.state == "completed" and run.acted_at is None
    if run.state != "open" and not unused:
        return False
    return run.submitted_by == _me(ctx) or ctx.can(MANAGE_RUNS_PERMISSION)


def _can_complete(run: ProcessRun, item: WaitingItem | None) -> bool:
    process = registry.registered_processes().get(run.process_code)
    return (
        item is not None
        and item.kind == StepKind.TASK
        and process is not None
        and process.complete is not None
    )


def _takes_send_back(code: str) -> bool:
    process = registry.registered_processes().get(code)
    return process is not None and DecisionAction.SEND_BACK in process.votes


def _item_rows(
    ctx: ListContext, ids: Sequence[UUID], waiting: Mapping[UUID, WaitingItem]
) -> list[dict[str, Any]]:
    """Rows for runs the caller has already found this person may see."""
    declarations = _declarations()
    runs = ctx.db.scalars(
        select(ProcessRun).where(
            ProcessRun.tenant_id == ctx.tenant_id,
            ProcessRun.id.in_(list(ids)),
            ProcessRun.process_code.in_(list(declarations)),
        )
    ).all()
    names = inbox.person_names(
        ctx.db, tenant_id=ctx.tenant_id, ids={run.submitted_by for run in runs}
    )
    positions = dict(
        ctx.db.execute(
            select(ProcessRunStep.run_id, ProcessRunStep.position).where(
                ProcessRunStep.tenant_id == ctx.tenant_id,
                ProcessRunStep.run_id.in_([run.id for run in runs]),
                ProcessRunStep.state == StepState.OPEN,
            )
        ).all()
    )
    by_id = {}
    for run in runs:
        declaration = declarations[run.process_code]
        item = waiting.get(run.id)
        title = run.title or declaration.title or declaration.code
        link = page_of(
            run.subject_id, kind=declaration.kind, link=declaration.link or ""
        )
        by_id[run.id] = {
            "id": str(run.id),
            "title": title,
            "open": {"label": title, "href": link},
            "kind": declaration.title or declaration.code,
            "submitted_by": names.get(run.submitted_by, ""),
            "submitted_at": run.created_at,
            "status": _status(str(run.state)),
            "step": item.label if item else "",
            "due_on": item.due_on if item else None,
            "amount": _amount_text(run.facts.get(declaration.limited_fact or "")),
            # what the one version covers; never drawn
            "position": positions.get(run.id, 0) if run.state == "open" else 0,
            "digest": run.content_digest,
            "state_code": str(run.state),
            "waiting_kind": str(item.kind) if item else "",
            "can_complete": _can_complete(run, item),
            "can_cancel": _can_cancel(ctx, run),
            "takes_send_back": _takes_send_back(run.process_code),
        }
    return [by_id[i] for i in ids if i in by_id]


def _version(position: object, digest: str, state: str) -> str:
    return f"{position}|{digest}|{state}"


def _database_window(
    ctx: ListContext, query: Any, view: str, *, offset: int, limit: int
) -> tuple[list[dict[str, Any]], int]:
    ids, total = inbox.page_runs(
        ctx.db,
        tenant_id=ctx.tenant_id,
        person_id=_me(ctx),
        view=view,
        search=query.search or "",
        sort_by=query.sort_by,
        descending=query.sort_dir == "desc",
        offset=offset,
        limit=limit,
        declarations=_declarations(),
    )
    return _item_rows(ctx, ids, _waiting(ctx) if ids else {}), total


def _kind_row(one: WaitingKind) -> dict[str, Any]:
    title = f"{one.label} ({one.count}{'+' if one.more else ''})"
    return {
        "id": f"kind:{one.code}",
        "title": title,
        "open": {"label": title, "list": one.list_code, "filters": one.filters},
        "kind": one.label,
        "submitted_by": "",
        "submitted_at": one.oldest,
        "status": _status("open"),
        "step": "",
        "due_on": None,
        "amount": "",
        "position": 0,
        "digest": "",
        "state_code": "",
        "waiting_kind": "",
        "can_complete": False,
        "can_cancel": False,
        "takes_send_back": False,
    }


def _under_process(ctx: ListContext) -> Any:
    return select(ProcessRun.subject_id).where(
        ProcessRun.tenant_id == ctx.tenant_id, ProcessRun.state == RunState.OPEN
    )


def _asked_now(ctx: ListContext, record_id: UUID) -> bool:
    runs = ctx.db.scalars(
        select(ProcessRun).where(
            ProcessRun.tenant_id == ctx.tenant_id,
            ProcessRun.subject_id == str(record_id),
            ProcessRun.state == RunState.OPEN,
        )
    ).all()
    declarations = _declarations()
    return any(
        processes.decides_now(
            ctx.db, run, declarations[run.process_code], _people(ctx), _me(ctx)
        )
        for run in runs
        if run.process_code in declarations
    )


def _menu_count(ctx: ListContext) -> str:
    """The rows of "Waiting for me" counted: steps, and records by kind."""
    kinds = waiting_kinds(ctx)
    waiting = _waiting(ctx)
    total = len(waiting.keys() | _nobody(ctx).keys())
    total += sum(one.count for one in kinds)
    return f"{total}{'+' if any(one.more for one in kinds) else ''}" if total else ""


def _nobody(ctx: ListContext) -> dict[UUID, str]:
    """The runs nobody can approve, with the step, for whoever may choose who."""
    if not ctx.can(MANAGE_RUNS_PERMISSION):
        return {}
    return {
        step.run_id: step.label
        for step in processes.stuck_steps(
            ctx.db,
            tenant_id=ctx.tenant_id,
            declarations=_declarations(),
            people=_people(ctx),
        )
    }


def _nobody_rows(ctx: ListContext, mine: Mapping[UUID, Any]) -> list[dict[str, Any]]:
    stuck = {
        run_id: step for run_id, step in _nobody(ctx).items() if run_id not in mine
    }
    rows = _item_rows(ctx, list(stuck), {})
    for row in rows:
        row["status"] = {"label": "Nobody can approve", "tone": "negative"}
        row["step"] = stuck[UUID(row["id"])]
        row["open"] = {
            "label": row["title"],
            "list": RUNS,
            "filters": {"part": "stuck"},
        }
    return rows


install_process_road(ProcessRoad(subjects=_under_process, decides=_asked_now))
install_menu_count("approvals.items", MenuCount(right=READ, count=_menu_count))


class ItemReader(ComputedReader):
    """Waiting is worked out by the engine's rules; the other views are read a
    page at a time."""

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        view = query.filter_value("part")
        if view in ("submitted", "decided"):
            return _database_window(
                ctx, query, view, offset=query.offset, limit=query.per_page
            )[0]
        return super().page(ctx, query)

    def count(self, ctx: ListContext, query: Any) -> int:
        view = query.filter_value("part")
        if view in ("submitted", "decided"):
            return _database_window(ctx, query, view, offset=0, limit=0)[1]
        return super().count(ctx, query)

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[dict[str, Any]]:
        view = query.filter_value("part")
        if view in ("submitted", "decided"):
            return _database_window(ctx, query, view, offset=0, limit=limit)[0]
        return super().rows(ctx, query, limit=limit)

    def all_rows(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        waiting = _waiting(ctx)
        rows = _item_rows(ctx, list(waiting), waiting)
        rows += _nobody_rows(ctx, waiting)
        # What waits without a process, one row for each kind of record.
        rows += [_kind_row(one) for one in waiting_kinds(ctx)]
        # what is put aside is shown under its own tab; the menu still counts it
        aside = put_aside.held(ctx.db, ctx.tenant_id, _me(ctx))
        wanted = query.filter_value("part") == "aside"
        rows = [
            {**row, "aside_until": aside.get(row["id"])}
            for row in rows
            if (row["id"] in aside) is wanted
        ]
        return searched(query, rows, "title", "kind", "submitted_by")

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        waiting = _waiting(ctx)
        seen = [
            run_id
            for run_id in (_uuid(raw) for raw in ids)
            if run_id is not None and _concerns(ctx, run_id)
        ]
        aside = put_aside.held(ctx.db, ctx.tenant_id, _me(ctx))
        return {
            row["id"]: {**row, "aside_until": aside.get(row["id"])}
            for row in _item_rows(ctx, seen, waiting)
        }


def _concerns(ctx: ListContext, run_id: UUID) -> bool:
    return (
        inbox.get_item(
            ctx.db,
            tenant_id=ctx.tenant_id,
            person_id=_me(ctx),
            run_id=run_id,
            declarations=_declarations(),
            people=_people(ctx),
        )
        is not None
    )


def _read_item_version(ctx: ListContext, record_id: str) -> str | None:
    run_id = _uuid(record_id)
    if run_id is None:
        return None
    try:
        run = processes.lock_run(ctx.db, tenant_id=ctx.tenant_id, run_id=run_id)
    except RunNotFound:
        return None
    return _version(run.current_position or 0, run.content_digest, str(run.state))


_NOT_YOURS = T("approvals.refused.not_yours", "This is not waiting for you")
_OWN = T("approvals.refused.own", "You cannot decide your own request")
_TWICE = T("approvals.refused.twice", "Another person has to decide this step")
_NOT_ELIGIBLE = T("approvals.refused.eligible", "You cannot decide this step")
_DELEGATION = T("approvals.refused.delegation", "The delegation does not allow this")
_NOTE_NEEDED = T("approvals.refused.note", "Say why")
_REFUSED = T("approvals.refused.other", "This cannot be decided now")
_LOWERING: Final = T("approvals.refused.amounts", "Check the amounts and reasons")
_OLDER = T(
    "approvals.refused.older",
    "Whoever asked has changed or taken back this record since it was sent for "
    "approval, so nothing was recorded.",
)
_REFUSALS = {
    OlderVersion: _OLDER,
    SelfApprovalRefused: _OWN,
    DuplicateDecision: _TWICE,
    NotEligible: _NOT_ELIGIBLE,
    DelegationRefused: _DELEGATION,
    ReasonRequired: _NOTE_NEEDED,
    registry.LoweringRefused: _LOWERING,
}


def _line_rows(ctx: ListContext, record_id: str) -> list[LineRow]:
    """The lines this person may lower now: only while the step waits for them
    or for whom they stand in, and only these values."""
    run_id = _uuid(record_id)
    item = _waiting(ctx).get(run_id) if run_id is not None else None
    if item is None or item.kind != StepKind.APPROVAL:
        return []
    process = registry.registered_processes().get(item.process_code)
    if process is None or process.lowerable is None:
        return []
    found = process.lowerable(ctx.db, ctx.tenant_id, item.subject_id, False)
    return [
        LineRow(
            line.line_id,
            f"{line.label} ({line.currency}, claimed {line.claimed:,.2f})",
            str(line.allowed),
        )
        for line in found
    ]


def _approve_fields(ctx: ListContext, record_id: str | None) -> set[str]:
    lines = record_id is not None and _line_rows(ctx, record_id)
    return {"note", "lines"} if lines else {"note"}


def _lowered(given: str) -> tuple[registry.Lowered, ...]:
    if not given:
        return ()
    try:
        return tuple(
            registry.Lowered(
                str(row["id"]),
                Decimal(str(row["amount"]).replace(",", "").strip()),
                str(row.get("why") or ""),
                Decimal(str(row["version"])),
            )
            for row in json.loads(given)
        )
    except (ValueError, TypeError, KeyError, ArithmeticError):
        raise ActionRefused(_LOWERING) from None


def _decide(vote: DecisionAction):
    def command(
        ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
    ) -> None:
        run_id = _uuid(record_id)
        item = _waiting(ctx).get(run_id) if run_id is not None else None
        if item is None or item.kind != StepKind.APPROVAL:
            raise ActionRefused(_NOT_YOURS)
        # What the person was shown: the runner compared this version with the
        # stored one under the row lock.
        position, digest, _state = str(expected).split("|")
        ballot = registry.Ballot(
            tenant_id=ctx.tenant_id,
            subject_id=item.subject_id,
            shown=Shown(item.run_id, digest, int(position)),
            actor_id=_me(ctx),
            vote=vote,
            reason=(values.get("note") or "").strip() or None,
            on_behalf_of=item.on_behalf_of,
            lowered=_lowered(values.get("lines") or "")
            if vote is DecisionAction.APPROVE
            else (),
        )
        try:
            registry.decide(
                ctx.db, ballot=ballot, people=_people(ctx), code=item.process_code
            )
        except ApprovalError as error:
            if type(error).__name__ == "ContentChanged":
                raise RecordChanged(str(error)) from error
            raise ActionRefused(_REFUSALS.get(type(error), _REFUSED)) from error

    return command


def _can_decide(record: Mapping[str, Any]) -> bool:
    return record["waiting_kind"] == str(StepKind.APPROVAL)


def _can_send_back(record: Mapping[str, Any]) -> bool:
    return _can_decide(record) and bool(record.get("takes_send_back"))


def _vote_action(
    code: str,
    label: str,
    vote: DecisionAction,
    tone: str,
    effect: str,
    *,
    note_required: bool,
    lowers: bool = False,
    applies_to: Callable[[Mapping[str, Any]], bool] = _can_decide,
) -> ActionSpec:
    return ActionSpec(
        code,
        T(f"approvals.action.{code}", label),
        READ,
        _decide(vote),
        tone=tone,
        confirm=T(f"approvals.action.{code}.effect", effect),
        fields=(
            ActionField(
                "note",
                T("approvals.field.note", "Note"),
                "textarea",
                required=note_required,
                max_length=2000,
            ),
            *(
                (
                    ActionField(
                        "lines",
                        T("approvals.field.lines", "Amounts allowed"),
                        "textarea",
                    ),
                )
                if lowers
                else ()
            ),
        ),
        offered=_approve_fields if lowers else None,
        line_rows=_line_rows if lowers else None,
        applies_to=applies_to,
        unavailable=_NOT_YOURS,
        refusals=(_NOT_YOURS, _REFUSED, *_REFUSALS.values()),
        how=ActionKind.CHANGE,
    )


VOTES = (
    _vote_action(
        "approve",
        "Approve",
        DecisionAction.APPROVE,
        "positive",
        "Your approval is recorded.",
        note_required=False,
        lowers=True,
    ),
    _vote_action(
        "send_back",
        "Send back",
        DecisionAction.SEND_BACK,
        "warning",
        "The request goes back to the person who submitted it.",
        note_required=True,
        applies_to=_can_send_back,
    ),
    _vote_action(
        "reject",
        "Refuse",
        DecisionAction.REJECT,
        "negative",
        "The request is refused.",
        note_required=True,
    ),
)


def _complete(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    run_id = _uuid(record_id)
    item = _waiting(ctx).get(run_id) if run_id is not None else None
    if item is None or item.kind != StepKind.TASK:
        raise ActionRefused(_NOT_YOURS)
    position, digest, _state = str(expected).split("|")
    task = registry.Completion(
        tenant_id=ctx.tenant_id,
        subject_id=item.subject_id,
        shown=Shown(item.run_id, digest, int(position)),
        actor_id=_me(ctx),
        note=(values.get("note") or "").strip() or None,
    )
    try:
        registry.complete(
            ctx.db, task=task, people=_people(ctx), code=item.process_code
        )
    except ApprovalError as error:
        older = isinstance(error, OlderVersion)
        raise ActionRefused(_OLDER if older else _REFUSED) from error


def _run_of(ctx: ListContext, record_id: str) -> ProcessRun:
    """A run this person may see; anything else is refused."""
    run_id = _uuid(record_id)
    if run_id is None or not _concerns(ctx, run_id):
        raise ActionRefused(_REFUSED)
    return ctx.db.scalars(
        select(ProcessRun).where(
            ProcessRun.tenant_id == ctx.tenant_id, ProcessRun.id == run_id
        )
    ).one()


def _cancel(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    run = _run_of(ctx, record_id)
    request = registry.Cancellation(
        tenant_id=ctx.tenant_id,
        run_id=run.id,
        subject_id=run.subject_id,
        actor_id=_me(ctx),
        reason=(values.get("note") or "").strip(),
        managed=run.submitted_by != _me(ctx),
    )
    try:
        registry.cancel(
            ctx.db, request=request, people=_people(ctx), code=run.process_code
        )
    except ApprovalError as error:
        raise ActionRefused(_REFUSED) from error


def holder_options(ctx: ListContext) -> list[tuple[str, str]]:
    """People and roles, as ``person:<id>`` and ``role:<slug>``."""
    roles = ctx.db.execute(
        select(Role.slug, Role.slug)
        .where(Role.tenant_id == ctx.tenant_id)
        .order_by(Role.slug)
        .limit(_OFFERED)
    ).all()
    return [
        *((f"role:{slug}", f"Role: {name}") for slug, name in roles),
        *((f"person:{person}", name) for person, name in person_options(ctx)),
    ]


def _deputies(ctx: ListContext) -> Any:
    """Who may be offered to decide: current staff who may open approvals."""
    return role_rights.current_staff(ctx.db, ctx.tenant_id, code=READ)


def person_options(ctx: ListContext) -> list[tuple[str, str]]:
    rows = ctx.db.execute(
        _deputies(ctx).order_by(Party.display_name, Party.id).limit(_OFFERED)
    ).all()
    return [(str(person), str(name)) for person, name in rows]


def may_be_chosen(ctx: ListContext, person: UUID) -> bool:
    """The same rule, asked by the command itself."""
    return ctx.db.execute(_deputies(ctx).where(Party.id == person)).first() is not None


def who_of(value: str) -> Who:
    kind, _, ref = value.partition(":")
    return Who(WhoKind(kind), ref)


def _reassign(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    run = _run_of(ctx, record_id)
    declaration = _declarations().get(run.process_code)
    position = str(expected).split("|")[0]
    if declaration is None:
        raise ActionRefused(_REFUSED)
    try:
        assignee = who_of(values["assignee"])
        if assignee.kind is WhoKind.PERSON and not may_be_chosen(
            ctx, UUID(assignee.ref)
        ):
            raise ActionRefused(_REFUSED)
        processes.reassign_step(
            ctx.db,
            tenant_id=ctx.tenant_id,
            declaration=declaration,
            run_id=run.id,
            position=int(position),
            assignees=(assignee,),
            reassigned_by=_me(ctx),
            reason=values.get("note") or "",
            people=_people(ctx),
        )
    except (ApprovalError, KeyError, ValueError) as error:
        raise ActionRefused(_REFUSED) from error


def named_steps(db: Any, tenant_id: UUID, person: UUID) -> list[tuple[str, str]]:
    """``("run:position", words)`` of the unfinished steps of open requests that
    name this person themselves (a role or a manager follows by itself)."""
    mine = {"kind": str(WhoKind.PERSON), "ref": str(person)}
    rows = db.execute(
        select(ProcessRun, ProcessRunStep)
        .join(
            ProcessRunStep,
            (ProcessRunStep.tenant_id == ProcessRun.tenant_id)
            & (ProcessRunStep.run_id == ProcessRun.id),
        )
        .where(
            ProcessRun.tenant_id == tenant_id,
            ProcessRun.state == RunState.OPEN,
            ProcessRunStep.state.in_((StepState.OPEN, StepState.WAITING)),
        )
        .order_by(ProcessRun.created_at, ProcessRun.id)
    ).all()
    return [
        (f"{run.id}:{step.position}", f"{run.process_code}: {step.label}")
        for run, step in rows
        if mine in step.assignees
    ]


def hand_step(ctx: ListContext, key: str, holder: UUID, to: UUID) -> None:
    """The person's place on one step goes to another; the others stay."""
    run_id, _, position = key.partition(":")
    run = ctx.db.get(ProcessRun, UUID(run_id))
    if run is None or run.tenant_id != ctx.tenant_id:
        raise ActionRefused(_REFUSED)
    declaration = _declarations().get(run.process_code)
    step = ctx.db.scalar(
        select(ProcessRunStep).where(
            ProcessRunStep.tenant_id == ctx.tenant_id,
            ProcessRunStep.run_id == run.id,
            ProcessRunStep.position == int(position),
        )
    )
    mine = {"kind": str(WhoKind.PERSON), "ref": str(holder)}
    if declaration is None or step is None or mine not in step.assignees:
        raise ActionRefused(_REFUSED)
    taking = Who(WhoKind.PERSON, str(to))
    assignees = [Who(WhoKind(a["kind"]), a["ref"]) for a in step.assignees if a != mine]
    if taking not in assignees:
        assignees.append(taking)
    try:
        processes.reassign_step(
            ctx.db,
            tenant_id=ctx.tenant_id,
            declaration=declaration,
            run_id=run.id,
            position=int(position),
            assignees=tuple(assignees),
            reassigned_by=_me(ctx),
            reason="Handed over: the person is leaving",
            people=_people(ctx),
        )
    except (ApprovalError, KeyError, ValueError) as error:
        raise ActionRefused(_REFUSED) from error


def _note(required: bool) -> ActionField:
    return ActionField(
        "note",
        T("approvals.field.note", "Note"),
        "textarea",
        required=required,
        max_length=2000,
    )


CANCEL = ActionSpec(
    "cancel",
    T("approvals.action.cancel", "Cancel"),
    READ,
    _cancel,
    tone="negative",
    confirm=T("approvals.action.cancel.effect", "The request is cancelled."),
    fields=(_note(True),),
    applies_to=lambda record: bool(record["can_cancel"]),
    unavailable=T("approvals.action.cancel.unavailable", "This cannot be cancelled"),
    refusals=(_REFUSED,),
    how=ActionKind.CHANGE,
)

REASSIGN = ActionSpec(
    "reassign",
    T("approvals.action.reassign", "Reassign"),
    MANAGE_RUNS_PERMISSION,
    _reassign,
    confirm=T("approvals.action.reassign.effect", "Who may act on this step changes."),
    fields=(
        ActionField(
            "assignee",
            T("approvals.field.assignee", "To"),
            "select",
            required=True,
            options=holder_options,
        ),
        _note(True),
    ),
    applies_to=lambda record: record["state_code"] == "open",
    unavailable=T("approvals.action.reassign.unavailable", "Not open"),
    refusals=(_REFUSED,),
    how=ActionKind.CHANGE,
)

COMPLETE = ActionSpec(
    "complete",
    T("approvals.action.complete", "Done"),
    READ,
    _complete,
    tone="positive",
    confirm=T("approvals.action.complete.effect", "The task is marked done."),
    fields=(_note(False),),
    applies_to=lambda record: bool(record["can_complete"]),
    unavailable=_NOT_YOURS,
    refusals=(_NOT_YOURS, _REFUSED, _OLDER),
    how=ActionKind.CHANGE,
)


_PAST_DAY: Final = T("approvals.refused.aside_day", "Choose a day after today")


def _set_aside(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    try:
        until = date.fromisoformat(values.get("until") or "")
    except ValueError:
        raise ActionRefused(_PAST_DAY) from None
    if until <= company_day(ctx.db, ctx.tenant_id, ctx.now):
        raise ActionRefused(_PAST_DAY)
    run_id = _uuid(record_id)
    if run_id is None or not _concerns(ctx, run_id):
        raise ActionRefused(_NOT_YOURS)
    put_aside.put(ctx.db, ctx.tenant_id, _me(ctx), str(run_id), until)


def _bring_back(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    put_aside.bring_back(ctx.db, ctx.tenant_id, _me(ctx), str(record_id))


PUT_ASIDE = ActionSpec(
    "put_aside",
    T("approvals.action.put_aside", "Put aside"),
    READ,
    _set_aside,
    confirm=T(
        "approvals.action.put_aside.effect",
        "It leaves your waiting list until that day and stays counted.",
    ),
    fields=(
        ActionField(
            "until",
            T("approvals.field.until", "Until"),
            "date",
            required=True,
        ),
    ),
    applies_to=lambda record: (
        record["state_code"] == "open" and not record.get("aside_until")
    ),
    unavailable=T("approvals.action.put_aside.unavailable", "Not waiting"),
    refusals=(_PAST_DAY, _NOT_YOURS),
    how=ActionKind.CHANGE,
)

BRING_BACK = ActionSpec(
    "bring_back",
    T("approvals.action.bring_back", "Bring back"),
    READ,
    _bring_back,
    confirm=T(
        "approvals.action.bring_back.effect", "It is in your waiting list again."
    ),
    applies_to=lambda record: bool(record.get("aside_until")),
    unavailable=T("approvals.action.bring_back.unavailable", "Not put aside"),
    how=ActionKind.CHANGE,
)


ITEM_ACTIONS = (*VOTES, COMPLETE, CANCEL, REASSIGN, PUT_ASIDE, BRING_BACK)


def column(key: str, label: str, kind: str = "text", **how: Any) -> ColumnSpec:
    return ColumnSpec(key, T(f"approvals.col.{key}", label), True, kind=kind, **how)


ITEM_CATALOGUE = ColumnCatalogueSpec(
    ITEMS,
    (
        column("title", "Request", sortable=True, priority=1),
        column("kind", "Kind", sortable=True),
        column("submitted_by", "Submitted by", sortable=True),
        column("submitted_at", "Submitted", "date", sortable=True, priority=3),
        column("step", "Step", priority=3),
        column("due_on", "Due", "date"),
        column("aside_until", "Put aside until", "date", priority=3),
        column("amount", "Amount", priority=1),
        column("status", "Status", "status"),
    ),
    default_sort="submitted_at",
    default_direction="desc",
    page_size=25,
    page_sizes=(10, 25, 50, 100),
)

ITEM_LIST = ListSpec(
    code=ITEMS,
    title=T("approvals.list.items", "Approvals"),
    route="approvals_items",
    read=READ,
    columns=ITEMS,
    reader=ItemReader(),
    version=VersionSpec(
        of=lambda row: _version(row["position"], row["digest"], row["state_code"]),
        read=_read_item_version,
    ),
    filters=(
        FilterSpec(
            "part",
            T("approvals.filter.view", "View"),
            options=(
                ("submitted", T("approvals.view.submitted", "Submitted by me")),
                ("decided", T("approvals.view.decided", "Decided by me")),
                ("aside", T("approvals.view.aside", "Put aside")),
            ),
        ),
    ),
    tabs=(
        TabSpec("waiting", T("approvals.tab.waiting", "Waiting for me")),
        TabSpec(
            "submitted",
            T("approvals.tab.submitted", "Submitted by me"),
            {"part": "submitted"},
        ),
        TabSpec("aside", T("approvals.tab.aside", "Put aside"), {"part": "aside"}),
        TabSpec(
            "decided",
            T("approvals.tab.decided", "Decided by me"),
            {"part": "decided"},
        ),
    ),
    actions=ITEM_ACTIONS,
)


def _history(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    run_id = _uuid(record_id)
    if not ctx.can(READ) or run_id is None or not _concerns(ctx, run_id):
        return ()
    lines = inbox.run_history(ctx.db, tenant_id=ctx.tenant_id, run_id=run_id)
    lines = tuple(reversed(lines))[offset : offset + limit]
    names = inbox.person_names(
        ctx.db,
        tenant_id=ctx.tenant_id,
        ids={
            person
            for line in lines
            for person in (line.person_id, line.on_behalf_of)
            if person is not None
        },
    )
    entries = []
    for index, line in enumerate(lines, start=offset):
        parts = [line.action.replace("_", " ").capitalize()]
        if line.step:
            parts.append(line.step)
        if line.on_behalf_of is not None:
            parts.append(names.get(line.on_behalf_of, ""))
        if line.reason:
            parts.append(line.reason)
        entries.append(
            Entry(
                id=str(index),
                when=line.at,
                who=names.get(line.person_id, "") if line.person_id else "",
                text=" · ".join(parts),
            )
        )
    return tuple(entries)


FACT_CATALOGUE = ColumnCatalogueSpec(
    f"{FACTS}.facts",
    (
        column("title", "Request", required=True),
        column("open", "Open", "record_link", priority=1),
        column("kind", "Kind", priority=1),
        column("status", "Status", "status", required=True),
        column("amount", "Amount", priority=1),
        column("submitted_by", "Submitted by", priority=1),
        column("submitted_at", "Submitted", "date", priority=1),
        column("step", "Step", priority=1),
        column("due_on", "Due", "date", priority=1),
    ),
)


def _explained(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    run_id = _uuid(record_id)
    if not ctx.can(READ) or run_id is None or not _concerns(ctx, run_id):
        return ()
    run = ctx.db.get(ProcessRun, run_id)
    if run is None or run.tenant_id != ctx.tenant_id:
        return ()
    process = registry.registered_processes().get(run.process_code)
    if process is None:
        return ()
    # what the record's owner explains, and private words: only to the one
    # asked to decide now, on this screen only
    if not processes.decides_now(
        ctx.db, run, process.declaration, _people(ctx), _me(ctx)
    ):
        return ()
    said: tuple[tuple[str, str], ...] = ()
    if process.explain is not None:
        said = process.explain(ctx.db, ctx.tenant_id, run.subject_id)
    subject = _uuid(run.subject_id)
    if process.record is not None and subject is not None:
        said = (
            *said,
            *private_words(ctx, process.record, subject),
        )
    return tuple(
        Entry(id=str(index), when=run.created_at, who="", text=f"{label}: {text}")
        for index, (label, text) in enumerate(said)
        if text
    )[offset : offset + limit]


ITEM_RECORD = RecordSpec(
    kind=ITEM_KIND,
    name=T("approvals.record.item", "Approval"),
    list_code=ITEMS,
    route="approvals_item",
    title="title",
    subtitle="kind",
    badges=("status",),
    facts=f"{FACTS}.facts",
    sections=(
        EntriesSection(
            "why",
            T("approvals.record.why", "What it is for"),
            _explained,
            read=READ,
        ),
        EntriesSection(
            "history",
            T("approvals.record.history", "History"),
            _history,
            read=READ,
        ),
    ),
)


# ── Runs a manager oversees ─────────────────────────────────────────────────


class RunReader(PagedReader):
    """Every open item, or (``stuck``) those too few people can act on."""

    def window(
        self, ctx: ListContext, query: Any, *, offset: int, limit: int
    ) -> tuple[list[dict[str, Any]], int]:
        if query.filter_value("part") != "stuck":
            return _database_window(ctx, query, "all", offset=offset, limit=limit)
        blocked = processes.blocked_steps(
            ctx.db,
            tenant_id=ctx.tenant_id,
            viewed_by=_me(ctx),
            declarations=_declarations(),
            people=_people(ctx),
        )
        ids = list(dict.fromkeys(step.run_id for step in blocked))
        rows = _item_rows(ctx, ids, {})
        rows = searched(query, rows, "title", "kind", "submitted_by")
        return rows[offset : offset + limit], len(rows)

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        wanted = [u for u in (_uuid(raw) for raw in ids) if u is not None]
        return {row["id"]: row for row in _item_rows(ctx, wanted, {})}


RUN_CATALOGUE = ColumnCatalogueSpec(
    RUNS,
    (
        column("title", "Request", sortable=True, priority=1),
        column("kind", "Kind", sortable=True),
        column("submitted_by", "Submitted by", sortable=True),
        column("submitted_at", "Submitted", "date", sortable=True, priority=3),
        column("amount", "Amount", priority=1),
        column("status", "Status", "status"),
    ),
    default_sort="submitted_at",
    default_direction="desc",
    page_size=25,
    page_sizes=(10, 25, 50, 100),
)

RUN_LIST = ListSpec(
    code=RUNS,
    title=T("approvals.list.runs", "All requests"),
    route="approvals_runs",
    read=MANAGE_RUNS_PERMISSION,
    columns=RUNS,
    reader=RunReader(),
    version=ITEM_LIST.version,
    filters=(
        FilterSpec(
            "part",
            T("approvals.filter.view", "View"),
            options=(("stuck", T("approvals.view.stuck", "Stuck")),),
        ),
    ),
    tabs=(
        TabSpec("open", T("approvals.tab.open", "Open")),
        TabSpec("stuck", T("approvals.tab.stuck", "Stuck"), {"part": "stuck"}),
    ),
    actions=(CANCEL, REASSIGN),
)

__all__ = [
    "ITEM_CATALOGUE",
    "FACT_CATALOGUE",
    "ITEM_KIND",
    "ITEM_LIST",
    "ITEM_RECORD",
    "READ",
    "RUN_CATALOGUE",
    "RUN_LIST",
]
