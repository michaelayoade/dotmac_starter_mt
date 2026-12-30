"""The line of time of one record: what the automations did with it and with the
records that hang on it, what waits, what failed and why, and what would happen
next. One declared list, drawn on the record's page by its relation.

Each step is read with the asking person's own rights: a step on a record they
may not see says only "Another step". Reads only; nothing is queued or sent.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.lists import FilterSpec, ListContext, ListSpec
from dotmac_kernel.records import RelationSpec
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from sqlalchemy import select

from dotmac_workflow_runtime import automations as rules
from dotmac_workflow_runtime.automation_models import (
    AutomationRule,
    AutomationRun,
    AutomationSetActor,
)
from dotmac_workflow_runtime.ready_steps import (
    linked_kinds,
    owner_name,
    resources,
    step_of,
)

CODE: Final = "workflow_runtime.record_line"
ROUTE: Final = "record_line"
READ: Final = "workflow_runtime.record_line.read"
_TITLE: Final = LocalizedText(
    "workflow.record_line.title", "What the automations do with this record"
)
#: The kinds whose page shows the line.
ON_PAGES: Final = ("lead",)
_MOST_LINKED: Final = 200
_MOST_RUNS: Final = 500
_STATES: Final = {
    "done": "Done",
    "waiting": "Waiting",
    "failed": "Failed",
    "skipped": "Skipped",
}


def _column(key: str, label: str, kind: str = "text", **how: Any) -> ColumnSpec:
    words = LocalizedText(f"workflow.record_line.{key}", label)
    return ColumnSpec(key, words, True, kind=kind, **how)


CATALOGUE: Final = ColumnCatalogueSpec(
    CODE,
    (
        _column("what", "Step", priority=1),
        _column("state", "State", priority=1),
        _column("why", "What happened, or what it waits for", priority=1),
        _column("record", "On"),
        _column("whom", "Answered for by"),
        _column("when", "When", "date", sortable=True),
    ),
    default_sort="when",
    default_direction="asc",
    page_size=25,
    page_sizes=(10, 25, 50, 100),
)


def _related(
    ctx: ListContext, kind: str, record_id: UUID, kinds: set[str]
) -> dict[str, list[UUID]]:
    """The record and, of each kind a rule is about, those that link to it (in
    at most two steps: an order links to the quote that links to the lead).
    Their ids only; what may be seen of them is asked afterwards."""
    found: dict[str, list[UUID]] = {kind: [record_id]}
    for _ in range(2):
        for code in sorted(kinds - set(found)):
            item = resources().get(code)
            if item is None:
                continue
            model: Any = item.model
            for name, other in linked_kinds(item).items():
                held = found.get(other.model.__kind__.code)
                if not held:
                    continue
                ids = list(
                    ctx.db.scalars(
                        select(model.id)
                        .where(
                            model.tenant_id == ctx.tenant_id,
                            getattr(model, name).in_(held),
                        )
                        .limit(_MOST_LINKED)
                    )
                )
                if ids:
                    found[code] = ids
                    break
    return found


class _Seen:
    """What of one kind's records this person may see, and its own context."""

    def __init__(
        self, ctx: ListContext, code: str, ids: list[UUID], wanted: list[Any]
    ) -> None:
        self.item = resources().get(code)
        self.rows: dict[str, dict[str, Any]] = {}
        self.name = code
        if self.item is None:
            return
        kind = self.item.model.__kind__
        self.name = str(kind.name)
        mine = rules._context(
            ctx.db, ctx.tenant_id, UUID(ctx.actor_id), self.item, ctx.now
        )
        if mine.can(kind.read):
            names = {kind.title} | rules._fields_named(wanted)
            self.rows = rules.values_of(mine, self.item, ids, names)

    def title(self, record_id: UUID) -> str | None:
        row = self.rows.get(str(record_id))
        if row is None or self.item is None:
            return None
        return f"{self.name}: {rules.text_of(row.get(self.item.model.__kind__.title))}"


def _while(rule: AutomationRule) -> list[dict[str, Any]]:
    delivered = step_of(rule.set_code, rule.step_code) if rule.set_code else None
    return [
        {"field": name, "op": op, "value": value}
        for name, op, value in (() if delivered is None else delivered.while_)
    ]


def _label(rule: AutomationRule) -> str:
    delivered = step_of(rule.set_code, rule.step_code) if rule.set_code else None
    return rule.name if delivered is None else delivered.label


def _trigger(rule: AutomationRule, kind: str) -> str:
    if rule.event == "made":
        return f"when a {kind.lower()} is made"
    if rule.event == "changed":
        return f"when the {kind.lower()} is changed"
    if rule.event == "status":
        return f"when the {kind.lower()} reaches {rule.event_value}"
    if rule.event == "date":
        return f"{rule.offset_days} days after its {rule.event_value}"
    return f"at the next {rule.event_value}"


def _comes_again(rule: AutomationRule) -> bool:
    """A rule that runs each period is still to come after it ran, unless it
    takes a record once."""
    return rule.event == "schedule" and not (rule.once or rule.set_code)


def _row(
    key: str, when: datetime | None, what: str, state: str, why: str, on: str, whom: str
) -> dict[str, Any]:
    return {
        "id": key,
        "when": when,
        "what": what,
        "state": state,
        "why": why,
        "record": on,
        "whom": whom,
    }


def _hidden(key: str, when: datetime | None) -> dict[str, Any]:
    return _row(key, when, "Another step", "", "", "", "")


def line(ctx: ListContext, kind: str, record_id: UUID) -> list[dict[str, Any]]:
    """Past runs and waiting ones by their time, then what would come. Nothing
    for a record this person may not see."""
    if kind not in ON_PAGES or not ctx.can(READ):
        return []
    all_rules = list(
        ctx.db.scalars(
            select(AutomationRule)
            .where(AutomationRule.tenant_id == ctx.tenant_id)
            .order_by(AutomationRule.position, AutomationRule.name)
        )
    )
    related = _related(ctx, kind, record_id, {r.record_kind for r in all_rules})
    wanted = {
        code: [
            condition
            for rule in all_rules
            if rule.record_kind == code
            for condition in (*rule.conditions, *_while(rule))
        ]
        for code in related
    }
    seen = {code: _Seen(ctx, code, ids, wanted[code]) for code, ids in related.items()}
    if str(record_id) not in seen[kind].rows:
        return []
    owners = dict(
        ctx.db.execute(
            select(AutomationSetActor.id, AutomationSetActor.owner_id).where(
                AutomationSetActor.tenant_id == ctx.tenant_id
            )
        ).all()
    )

    def whom(rule: AutomationRule) -> str:
        owner = owners.get(rule.maker_id, rule.maker_id)
        return owner_name(ctx.db, ctx.tenant_id, owner)

    by_id = {rule.id: rule for rule in all_rules}
    every = [one for ids in related.values() for one in ids]
    runs = ctx.db.scalars(
        select(AutomationRun)
        .where(
            AutomationRun.tenant_id == ctx.tenant_id,
            AutomationRun.record_id.in_(every),
        )
        .order_by(AutomationRun.made_at, AutomationRun.id)
        .limit(_MOST_RUNS)
    ).all()
    out: list[dict[str, Any]] = []
    ran: set[tuple[UUID, UUID]] = set()
    for run in runs:
        rule = by_id.get(run.rule_id)
        if rule is None or run.record_id not in related.get(rule.record_kind, ()):
            continue
        ran.add((rule.id, run.record_id))
        on = seen[rule.record_kind].title(run.record_id)
        when = run.finished_at or run.made_at
        if on is None:
            out.append(_hidden(str(run.id), when))
            continue
        why = run.outcome
        # before it has failed once it is at work, not to be tried again
        if run.status == "waiting" and run.try_at is not None and why:
            why = f"{why} Tried again after {run.try_at:%Y-%m-%d %H:%M} UTC."
        state = _STATES[run.status]
        out.append(
            _row(str(run.id), when, _label(rule), state, why.strip(), on, whom(rule))
        )
    stopped = rules.stopped(ctx.db, ctx.tenant_id)
    for rule in all_rules:
        if not rule.enabled or rule.paused_reason or stopped:
            continue
        held = seen.get(rule.record_kind)
        if held is None:
            item = resources().get(rule.record_kind)
            if item is None or kind not in {
                other.model.__kind__.code for other in linked_kinds(item).values()
            }:
                continue  # it has nothing to do with this record
            name = str(item.model.__kind__.name)
            why = f"After there is a {name.lower()}: {_trigger(rule, name)}."
            key = f"next:{rule.id}"
            out.append(_row(key, None, _label(rule), "To come", why, "", whom(rule)))
            continue
        for one in related[rule.record_kind]:
            if (rule.id, one) in ran and not _comes_again(rule):
                continue
            key = f"next:{rule.id}:{one}"
            on = held.title(one)
            if on is None:
                out.append(_hidden(key, None))
                continue
            row = held.rows[str(one)]
            holds = rules.met(row, rule.conditions, {}) and rules.met(
                row, _while(rule), {}
            )
            trigger = _trigger(rule, held.name)
            why = (
                f"Runs {trigger}."
                if holds
                else f"Would not run today: its conditions are not met ({trigger})."
            )
            state = "To come" if holds else "Not as it stands"
            out.append(_row(key, None, _label(rule), state, why, on, whom(rule)))
    return out


class _Reader:
    """The record is named by the filters; without it the list is empty."""

    def _all(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        said = dict(query.filters)
        kind = next((k for k in ON_PAGES if said.get(k)), "")
        try:
            record_id = UUID(said.get(kind, ""))
        except ValueError:
            return []
        found = line(ctx, kind, record_id)
        if query.sort_dir == "desc":
            found.reverse()
        return found

    def page(self, ctx: ListContext, query: Any) -> Sequence[dict[str, Any]]:
        return self._all(ctx, query)[query.offset : query.offset + query.per_page]

    def count(self, ctx: ListContext, query: Any) -> int:
        return len(self._all(ctx, query))

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[dict[str, Any]]:
        return self._all(ctx, query)[:limit]

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return [row["id"] for row in self.rows(ctx, query, limit=limit)]

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        return {}  # a line is read with its record only


LIST: Final = ListSpec(
    code=CODE,
    title=_TITLE,
    route=ROUTE,
    read=READ,
    columns=CODE,
    reader=_Reader(),
    # one filter per kind: it is what the record page's relation fills in
    filters=tuple(
        FilterSpec(
            kind,
            LocalizedText(f"workflow.record_line.of_{kind}", kind.capitalize()),
            record=kind,
        )
        for kind in ON_PAGES
    ),
)

RELATIONS: Final = tuple(
    RelationSpec(
        key="automation_line",
        label=_TITLE,
        of=kind,
        list_code=CODE,
        filter=kind,
    )
    for kind in ON_PAGES
)

__all__ = ["CATALOGUE", "LIST", "READ", "RELATIONS", "ROUTE", "line"]
