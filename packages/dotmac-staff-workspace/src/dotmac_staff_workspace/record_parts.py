"""The lines and added blocks of a record, on its form and its page.

A kind with lines (`dotmac_kernel.doctype_resource.resource(lines=...)`) edits
them in the record's own form; a module's added fields are a block of their own
in the same form. Both are saved with the record in one go (`save_parts`). The
page draws them from the same declarations, under the reader's own rights.

No script is needed: "Add line", "Up", "Down" and "Remove" send the form and
draw it again without saving.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

from dotmac_kernel import other_work
from dotmac_kernel.doctype import field_of
from dotmac_kernel.doctype_resource import (
    Block,
    Resource,
    block_row,
    blocks_of,
    line_rows,
    own_values,
    resource_of,
    secret_fields,
    secret_states,
    totals,
)
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_actions import offers
from dotmac_kernel.record_own_fields import OWN_BLOCK, OwnField, own_fields
from fastapi import Request

from dotmac_staff_workspace import list_view
from dotmac_staff_workspace.list_routes import Opened, open_list, with_names
from dotmac_staff_workspace.list_view import _field_options

__all__ = [
    "Parts",
    "line_sections",
    "open_parts",
    "other_work_panel",
    "secret_context",
    "secret_facts",
]

#: The name of the button that changes which lines a form shows.
BUTTON = "_line"
#: A part's box is named ``line-<kind>-<row>-<field>``: no name holds a "-",
#: and the id made of it stays a plain selector for the type-to-search box.
_PREFIXES = ("line-", "block-")
_OWN = ("id", "version", "remove", "changed")

Rows = dict[str, list[dict[str, str]]]
Resolve = Callable[..., dict[str, str]]
Views = Callable[..., list[dict[str, Any]]]


@dataclass(frozen=True)
class Parts:
    request: Request
    item: Resource
    #: The record's own context, with the rights of its lines and blocks.
    ctx: ListContext
    #: Line kind code to the list of those lines, for this person.
    lines: Mapping[str, tuple[Resource, Opened]]
    blocks: Mapping[str, Block]
    #: The organisation's own fields of this kind.
    own: tuple[OwnField, ...] = ()

    def split(
        self, form: Mapping[str, list[str]]
    ) -> tuple[dict[str, list[str]], dict[str, list[str]], str]:
        """What was posted: the record's own boxes, the parts', the button."""
        own = {
            name: value
            for name, value in form.items()
            if name != BUTTON and not name.startswith(_PREFIXES)
        }
        rest = {
            name: value for name, value in form.items() if name.startswith(_PREFIXES)
        }
        return own, rest, (form.get(BUTTON) or [""])[0]

    def stored(self, record_id: str | None) -> tuple[Rows, Rows]:
        """The lines and blocks as they are saved."""
        lines: Rows = {}
        blocks: Rows = {}
        for code, (line, _) in self.lines.items():
            lines[code] = (
                [] if record_id is None else line_rows(self.ctx, line, record_id)
            )
        for code, block in self.blocks.items():
            values: dict[str, str] = {}
            version = "new"
            if record_id is not None:
                values, version = block_row(self.ctx, block, _uuid(record_id))
            blocks[code] = [{**values, "version": version}]
        if self.own:
            found, version = own_values(
                self.ctx,
                self.item,
                None if record_id is None else _uuid(record_id),
            )
            blocks[OWN_BLOCK] = [{**found, "version": version}]
        return lines, blocks

    def posted(
        self, posted: Mapping[str, list[str]], resolve: Resolve
    ) -> tuple[Rows, Rows]:
        """The rows as typed, a looked-up record resolved to its id."""
        found: dict[tuple[str, str], dict[int, dict[str, list[str]]]] = {}
        for name, value in posted.items():
            what, code, number, field = [*name.split("-", 3), "", "", ""][:4]
            if not (number.isdigit() and field):
                continue
            row = found.setdefault((what, code), {}).setdefault(int(number), {})
            row[field] = value
        lines: Rows = {}
        for code, (_, opened) in self.lines.items():
            rows = found.get(("line", code), {})
            lines[code] = [
                self._typed_line(opened, rows[number], resolve)
                for number in sorted(rows)
            ]
        blocks: Rows = {}
        for code, block in self.blocks.items():
            typed = found.get(("block", code), {}).get(0)
            if typed is None:
                continue
            values = {name: value[0] for name, value in typed.items() if value}
            for name, (asked, _) in block.fields.items():
                if asked.kind == "checkbox":
                    values.setdefault(name, "0")
            blocks[code] = [
                {
                    name: text
                    for name, text in values.items()
                    if name in block.fields or name == "version"
                }
            ]
        typed = found.get(("block", OWN_BLOCK), {}).get(0)
        if self.own and typed is not None:
            names = {f.name for f in self.own} | {"version"}
            blocks[OWN_BLOCK] = [
                {
                    name: value[0]
                    for name, value in typed.items()
                    if value and name in names
                }
            ]
        return lines, blocks

    def _typed_line(
        self, opened: Opened, row: Mapping[str, list[str]], resolve: Resolve
    ) -> dict[str, str]:
        own = {name: row[name][0] for name in _OWN if row.get(name)}
        action = _action(opened, "change" if own.get("id") else "create")
        if action is None:
            return own
        boxes = {name: value for name, value in row.items() if name not in _OWN}
        values = resolve(self.request, opened, action, boxes, own.get("id"))
        return {
            **{k: v for k, v in values.items() if not k.endswith("_text")},
            **own,
        }

    def pressed(self, lines: Rows, button: str) -> Rows:
        """The rows after "add", "up", "down", "remove" or "keep"."""
        what, code, number = [*button.split(":"), "", "", ""][:3]
        rows = [dict(row) for row in lines.get(code, [])]
        at = int(number) if number.isdigit() else -1
        if what == "add" and code in self.lines:
            rows.append({})
        elif not 0 <= at < len(rows):
            return lines
        elif what == "up" and at:
            rows[at - 1], rows[at] = rows[at], rows[at - 1]
        elif what == "down" and at + 1 < len(rows):
            rows[at + 1], rows[at] = rows[at], rows[at + 1]
        elif what == "remove" and rows[at].get("id"):
            rows[at]["remove"] = "1"
        elif what == "remove":
            del rows[at]
        elif what == "keep":
            rows[at].pop("remove", None)
        return {**lines, code: rows}

    def after_conflict(
        self, record_id: str | None, lines: Rows, blocks: Rows
    ) -> tuple[Rows, Rows]:
        """Somebody saved in between: a row they changed shows what is saved and
        says so; every other row keeps what was typed."""
        now_lines, now_blocks = self.stored(record_id)
        out_lines: Rows = {}
        for code, rows in lines.items():
            saved = {row["id"]: row for row in now_lines.get(code, [])}
            kept = []
            for row in rows:
                own = row.get("id")
                if not own:
                    kept.append(row)
                elif own in saved and saved[own].get("version") == row.get("version"):
                    kept.append(row)
                elif own in saved:
                    kept.append({**saved[own], "changed": "1"})
            typed = {row.get("id") for row in rows}
            kept += [
                {**row, "changed": "1"}
                for row in now_lines.get(code, [])
                if row["id"] not in typed
            ]
            out_lines[code] = kept
        out_blocks: Rows = {}
        for code, typed_rows in blocks.items():
            saved_row = now_blocks[code][0]
            if typed_rows[0].get("version") == saved_row["version"]:
                out_blocks[code] = typed_rows
            else:
                out_blocks[code] = [{**saved_row, "changed": "1"}]
        return out_lines, out_blocks

    def views(
        self,
        record_id: str | None,
        lines: Rows,
        blocks: Rows,
        errors: Mapping[str, Any],
        draw: Views,
        error_text: Callable[[Any], str],
        label: Callable[[Any], str],
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for code, (line, opened) in self.lines.items():
            kind = line.model.__kind__
            rows = []
            for number, row in enumerate(lines.get(code, [])):
                own = row.get("id")
                action = _action(opened, "change" if own else "create")
                if action is None:
                    continue
                start = action.start(opened.ctx) if not row and action.start else {}
                values = {**start, **row}
                prefix = f"{code}.{number}."
                fields = draw(
                    opened,
                    self.request,
                    action,
                    values,
                    {
                        name.removeprefix(prefix): error
                        for name, error in errors.items()
                        if name.startswith(prefix)
                    },
                    None,
                    own,
                )
                rows.append(
                    {
                        "number": number,
                        "fields": [
                            # a removed row never holds the form back
                            _named(
                                {**f, "required": False} if row.get("remove") else f,
                                f"line-{code}-{number}-",
                            )
                            for f in fields
                            if f["name"] != kind.parent
                        ],
                        "hidden": [
                            (f"line-{code}-{number}-{name}", row[name])
                            for name in ("id", "version", "remove")
                            if row.get(name)
                        ],
                        "removed": bool(row.get("remove")),
                        "changed": bool(row.get("changed")),
                    }
                )
            out.append(
                {
                    "code": code,
                    "title": opened.label(opened.spec.title),
                    "lines": True,
                    "ordered": kind.numbered,
                    "rows": rows,
                    "totals": totals(line, lines.get(code, [])),
                }
            )
        for code, block in self.blocks.items():
            row = (blocks.get(code) or [{"version": "new"}])[0]
            fields = []
            for name, (asked, _) in block.fields.items():
                key = f"{code}.0.{name}"
                options = (
                    _field_options(
                        self.ctx,
                        asked,
                        label,
                        None,
                    )
                    if asked.kind == "select"
                    else []
                )
                fields.append(
                    {
                        "name": f"block-{code}-0-{name}",
                        "label": label(asked.label),
                        "kind": "text"
                        if asked.value_type in ("decimal", "money")
                        else asked.kind,
                        "required": asked.required,
                        "value": row.get(name, ""),
                        "error": error_text(errors[key]) if key in errors else "",
                        "options": options,
                        "search_url": "",
                        "text": "",
                        "now": None,
                    }
                )
            out.append(
                {
                    "code": code,
                    "title": block.model.__kind__.name,
                    "lines": False,
                    "rows": [
                        {
                            "number": 0,
                            "fields": fields,
                            "hidden": [(f"block-{code}-0-version", row["version"])],
                            "removed": False,
                            "changed": bool(row.get("changed")),
                        }
                    ],
                    "totals": [],
                }
            )
        if self.own:
            out.append(self._own_view(blocks, errors, error_text))
        return out

    def _own_view(
        self,
        blocks: Rows,
        errors: Mapping[str, Any],
        error_text: Callable[[Any], str],
    ) -> dict[str, Any]:
        row = (blocks.get(OWN_BLOCK) or [{"version": "new"}])[0]
        fields = []
        for own in self.own:
            held = row.get(own.name, "")
            options: list[tuple[str, str]] = []
            if own.kind == "yes_no":
                options = [("", ""), ("1", "Yes"), ("0", "No")]
            elif own.kind == "choice":
                above = dict(own.groups)
                options = [("", "")] + [
                    (
                        value,
                        f"{above.get(own.group_of.get(value, ''), '')} · {name}"
                        if own.group
                        else name,
                    )
                    for value, name, offered in own.choices
                    if offered or value == held
                ]
            key = f"{OWN_BLOCK}.0.{own.name}"
            fields.append(
                {
                    "name": f"block-{OWN_BLOCK}-0-{own.name}",
                    "label": own.label,
                    "kind": "select"
                    if options
                    else ("date" if own.kind == "date" else "text"),
                    "required": own.required,
                    "value": held,
                    "error": error_text(errors[key]) if key in errors else "",
                    "options": options,
                    "search_url": "",
                    "text": "",
                    "now": None,
                }
            )
        return {
            "code": OWN_BLOCK,
            "title": "Further fields",
            "lines": False,
            "rows": [
                {
                    "number": 0,
                    "fields": fields,
                    "hidden": [(f"block-{OWN_BLOCK}-0-version", row["version"])],
                    "removed": False,
                    "changed": bool(row.get("changed")),
                }
            ],
            "totals": [],
        }


def _named(view: Mapping[str, Any], prefix: str) -> dict[str, Any]:
    return {**view, "name": prefix + view["name"]}


def _uuid(value: str) -> Any:
    from uuid import UUID

    return UUID(value)


def _action(opened: Opened, code: str) -> Any | None:
    found = next((a for a in opened.spec.actions if a.code == code), None)
    return found if found is not None and opened.holds(found.permission) else None


def open_parts(request: Request, opened: Opened, action_code: str) -> Parts | None:
    """The parts of the record this form makes or changes; ``None``: none."""
    if action_code not in ("create", "change"):
        return None
    item = resource_of(opened.spec.code)
    if item is None:
        return None
    codes: set[str] = set(opened.ctx.permissions)
    lines: dict[str, tuple[Resource, Opened]] = {}
    for line in item.lines:
        target = open_list(
            request, opened.db, opened.tenant, opened.party, line.data.code
        )
        # lines a person may not change are not on their form
        if target is None or _action(target, "change") is None:
            continue
        codes.update(target.ctx.permissions)
        lines[line.model.__kind__.code] = (line, target)
    blocks: dict[str, Block] = {}
    for block in blocks_of(item):
        kind = block.model.__kind__
        if not all(opened.holds(c) for c in (kind.read, kind.change, block.owner)):
            continue
        codes.update((kind.read, kind.change, block.owner))
        blocks[kind.code] = block
    mine = own_fields(opened.ctx, item)
    kind = item.model.__kind__
    if not opened.holds(kind.change):
        mine = ()
    elif mine:
        codes.add(kind.change)
    if not lines and not blocks and not mine:
        return None
    ctx = replace(opened.ctx, permissions=frozenset(codes))
    return Parts(request, item, ctx, lines, blocks, mine)


def line_sections(
    request: Request,
    opened: Opened,
    ctx: ListContext,
    record_id: str,
    cells: Callable[..., list[tuple[Any, ...]]],
    page_path: str,
) -> list[dict[str, Any]]:
    """The lines on a record's page, in their order, with their totals."""
    item = resource_of(opened.spec.code)
    out: list[dict[str, Any]] = []
    for line in item.lines if item else ():
        target = open_list(
            request, opened.db, opened.tenant, opened.party, line.data.code
        )
        if target is None:
            continue
        # a line is seen through its record, whose read right this person holds
        asking = replace(
            target.ctx, permissions=target.ctx.permissions | ctx.permissions
        )
        stored = line_rows(asking, line, record_id)
        found = target.spec.reader.records(asking, [row["id"] for row in stored])
        parent = line.model.__kind__.parent
        shown = [
            column
            for column in target.catalogue.columns
            if column.key != parent
            and column.key in set(line.headings.values())
            and (column.permission is None or target.holds(column.permission))
        ]
        rows = with_names(
            target, asking, [found[r["id"]] for r in stored if r["id"] in found]
        )
        made = cells(request, rows, shown)
        out.append(
            {
                "key": line.model.__kind__.code,
                "title": target.label(target.spec.title),
                "heads": [target.label(column.label) for column in shown],
                "rows": _job_links(ctx, line, shown, rows, made),
                "totals": totals(line, stored),
                "acts": row_actions(target, asking, line, rows, page_path),
            }
        )
    return out


def _job_links(
    ctx: ListContext,
    item: Resource,
    shown: Sequence[Any],
    rows: Sequence[Mapping[str, Any]],
    made: list[tuple[Any, ...]],
) -> list[tuple[Any, ...]]:
    """A confirmed job of the other application links to it there."""
    at = next((n for n, c in enumerate(shown) if c.key == other_work.NAME), None)
    if at is None:
        return made
    out = []
    for row, cells in zip(rows, made, strict=True):
        record = ctx.db.get(item.model, UUID(str(row["id"])))
        href = other_work.address(ctx.db, ctx.tenant_id, record)
        if href:
            linked = replace(cells[at], href=href)
            cells = (*cells[:at], linked, *cells[at + 1 :])
        out.append(cells)
    return out


def other_work_panel(
    opened: Opened, ctx: ListContext, record_id: str
) -> list[dict[str, Any]]:
    """The link of a record's own job of the other application, where it has a
    confirmed one and the reader sees its name."""
    item = resource_of(opened.spec.code)
    if item is None or not any(
        c.key == other_work.NAME
        and (c.permission is None or opened.holds(c.permission))
        for c in opened.catalogue.columns
    ):
        return []
    record = ctx.db.get(item.model, UUID(record_id))
    href = other_work.address(ctx.db, ctx.tenant_id, record)
    if not href:
        return []
    name = str(record.other_work_name)  # type: ignore[union-attr]
    return [
        {
            "title": "Job in the other system",
            "facts": [
                {
                    "label": "Open it there",
                    "link": {"label": name, "href": href, "peek": ""},
                }
            ],
        }
    ]


def row_actions(
    target: Opened,
    ctx: ListContext,
    item: Resource,
    rows: list[Mapping[str, Any]],
    page_path: str,
    only: Sequence[str] | None = None,
) -> list[list[dict[str, str]]]:
    """For each row the actions this person may take on it now, each on the
    record's own action page, back to ``page_path``. Empty when there are none."""
    if not target.holds(item.model.__kind__.read):
        return []  # the action's page is the record's: it would not open
    out = []
    for row in rows:
        steps = (
            {o.code: o for o in offers(ctx, item.model, UUID(str(row["id"])))}
            if item.steps
            else {}
        )
        step_codes = {step.code for step in item.steps}
        views = list_view.action_views(
            target.spec,
            row,
            holds=target.holds,
            label=target.label,
            url=lambda a: "",
            ctx=ctx,
        )
        links = []
        for view, action in zip(
            views, [a for a in target.spec.actions if a.row], strict=True
        ):
            if not view["allowed"] or action.on != "record":
                continue
            if only is not None and action.code not in only:
                continue
            if action.code in step_codes:
                offer = steps.get(action.code)
                if offer is None or offer.why_not:
                    continue
            elif not view["applies"]:
                continue
            version = row.get("version")
            record_id = str(row["id"])
            if action.fields:
                href = target.links.form(
                    action.code, record_id, version, next=page_path
                )
            else:
                href = target.links.confirm(action.code, record_id, version)
                href += ("&" if "?" in href else "?") + urlencode({"next": page_path})
            links.append({"label": view["label"], "href": href})
        out.append(links)
    return out if any(out) else []


def secret_context(opened: Opened, ctx: ListContext, item: Resource) -> ListContext:
    """``ctx`` with this person's rights over the hidden fields."""
    kind = item.model.__kind__
    codes = {kind.change} if opened.holds(kind.change) else set()
    table = item.model.__table__
    for name in secret_fields(item):
        right = field_of(table.c[name]).show  # type: ignore[union-attr]
        if right and opened.holds(right):
            codes.add(right)
    return replace(ctx, permissions=ctx.permissions | codes)


def secret_facts(
    opened: Opened, ctx: ListContext, record_id: str, page_path: str
) -> list[dict[str, Any]]:
    """Each hidden field: Set or Not set, since when, and its own page for who
    may change or show it. Never the text."""
    item = resource_of(opened.spec.code)
    if item is None or not secret_fields(item):
        return []
    asking = secret_context(opened, ctx, item)
    out = []
    for state in secret_states(asking, item, record_id):
        text = opened.words.mine("secret_set" if state.is_set else "secret_not_set")
        if state.changed is not None:
            text = f"{text} · {state.changed:%Y-%m-%d}"
        fact: dict[str, Any] = {"label": state.label, "text": text}
        if state.may_change or state.may_show:
            fact["href"] = opened.links.secret(
                "secret", record_id, state.name, back=page_path
            )
        out.append(fact)
    return out
