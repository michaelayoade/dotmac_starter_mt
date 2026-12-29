"""What the model may look at, made from the record definitions.

Every look-up runs with the asking person's rights, on the data an
administrator released, and on fields that may leave the app. Nothing here
changes a record: a proposed action is written down and carried out only when
that person presses it (`record_actions.carry_out`, same rights)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import contributions
from dotmac_kernel.audit_columns import looks_secret, looks_sensitive
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import Dataset, DatasetQuery, Use, Viewer
from dotmac_kernel.doctype import kind_of
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.models import Base
from dotmac_kernel.record_actions import offers

#: Whole modules whose records never leave the app.
NEVER_DATA: Final = re.compile(r"^(payroll|compensation)\.")
#: Secret, identity, salary and bank words; on top of what a field declares.
NEVER_FIELD: Final = re.compile(
    r"salar|wage|payslip|gross_pay|net_pay|compensation|bank|account_(number|no|name)"
    r"|iban|swift|sort_code|bvn|(^|_)nin($|_)|national_id|identity|passport|tax_id"
    r"|(^|_)tin($|_)|pension|date_of_birth|password|token|secret|(^|_)pin($|_)"
)
MAX_ROWS: Final = 20
MAX_LINES: Final = 100
MAX_RESULT: Final = 8000


def released(codes: str, connection: str) -> frozenset[str]:
    """The data released to ``connection``. Each entry is ``data@connection``,
    so choosing another connection takes nothing with it."""
    found = (entry.strip().partition("@") for entry in codes.split(","))
    return frozenset(
        code for code, _, to in found if code and connection and to == connection
    )


def sharable(codes: str, connection: str) -> tuple[Dataset, ...]:
    """The data objects released to ``connection`` that may ever leave the app."""
    wanted = released(codes, connection)
    return tuple(
        data
        for data in contributions.installed_datasets()
        if data.code in wanted
        and not data.never_out
        and not NEVER_DATA.match(data.code)
    )


def fields(
    data: Dataset,
    holds: Callable[[str], bool],
    road: Use,
    *,
    free: bool = False,
) -> tuple[str, ...]:
    """``free``: this data's free text is released too."""
    return tuple(
        column.name
        for column in data.columns
        if not column.private
        and not column.whole
        and (free or not column.free_text)
        and data.allows(column.name, road)
        and not looks_secret(column.name)
        and not looks_sensitive(column.name)
        and not NEVER_FIELD.search(column.name)
        and (column.permission is None or holds(column.permission))
    )


def what_leaves(
    codes: str, connection: str, free_codes: str = ""
) -> list[dict[str, Any]]:
    """Each kind of data that could ever be released: the fields that would go
    (to somebody holding every right) and those that never do."""
    now = released(codes, connection)
    free = released(free_codes, connection) & now
    out = []
    for data in sorted(contributions.installed_datasets(), key=lambda d: d.code):
        if data.never_out or NEVER_DATA.match(data.code):
            continue
        all_of = fields(data, lambda code: True, Use.PAGE, free=True)
        sent = fields(data, lambda code: True, Use.PAGE, free=data.code in free)
        written = tuple(
            c.name for c in data.columns if c.free_text and c.name in all_of
        )
        out.append(
            {
                "code": data.code,
                "label": data.label,
                "released": data.code in now,
                "sent": sent,
                "free_text": written,
                "free_released": data.code in free,
                "kept": tuple(c.name for c in data.columns if c.name not in all_of),
            }
        )
    return out


def model_of(code: str) -> type | None:
    for mapper in Base.registry.mappers:
        kind = kind_of(mapper.local_table)  # type: ignore[arg-type]
        if kind is not None and kind.code == code:
            return mapper.class_
    return None


@dataclass(frozen=True)
class Looker:
    """One person looking: their context, their rights, the data they may ask."""

    ctx: ListContext
    person_id: UUID
    data: Mapping[str, Dataset]
    #: Codes whose free text is released to the connection too.
    free: frozenset[str] = frozenset()

    def fields(self, data: Dataset, road: Use) -> tuple[str, ...]:
        return fields(data, self.ctx.can, road, free=data.code in self.free)


def looker(
    db: Any,
    tenant_id: UUID,
    actor: Any,
    holds: Callable[[str], bool],
    released_codes: str,
    connection: str,
    free_codes: str = "",
) -> Looker:
    offered = sharable(released_codes, connection)
    wanted: set[str] = set()
    for data in offered:
        wanted.add(data.permission)
        wanted.update(c.permission for c in data.columns if c.permission)
        for item in data.filters:
            wanted.update(data.filter_rights(item.name))
    held = frozenset(code for code in wanted if code and holds(code))
    ctx = ListContext(
        db=db,
        tenant_id=tenant_id,
        actor=actor,
        actor_id=str(actor.id),
        now=datetime.now(UTC),
        permissions=held,
        audience=STAFF,
    )
    open_data = {d.code: d for d in offered if d.permission in held}
    free = released(free_codes, connection) & open_data.keys()
    return Looker(ctx, actor.id, open_data, free)


def _schema(properties: dict[str, Any], *required: str) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(required)}


def _about(who: Looker, data: Dataset) -> str:
    shown = ", ".join(who.fields(data, Use.LIST))
    narrowed = ", ".join(f.name for f in data.filters if not NEVER_FIELD.search(f.name))
    return f"{data.code} ({data.label}): {shown}; filters {narrowed}"


def declarations(who: Looker) -> list[dict[str, Any]]:
    """The tools offered, or none where the person may read nothing released."""
    if not who.data:
        return []
    code = {"type": "string", "enum": sorted(who.data)}
    text = {"type": "string"}
    about = "; ".join(_about(who, data) for _, data in sorted(who.data.items()))
    return [
        {
            "name": "search",
            "description": f"Find records. Data: {about}",
            "parameters": _schema(
                {
                    "record": code,
                    "words": {**text, "description": "words in the title"},
                    "filters": {"type": "object", "additionalProperties": text},
                },
                "record",
            ),
        },
        {
            "name": "read",
            "description": "Read one record by its id.",
            "parameters": _schema({"record": code, "id": text}, "record", "id"),
        },
        {
            "name": "propose_action",
            "description": "Suggest an action on a record. Nothing is done: the "
            "person sees the suggestion and decides.",
            "parameters": _schema(
                {"record": code, "id": text, "action": text, "reason": text},
                "record",
                "id",
                "action",
            ),
        },
    ]


def _rows(
    who: Looker,
    data: Dataset,
    road: Use,
    *,
    filters: Mapping[str, str] | None = None,
    ids: Sequence[str] = (),
    owners: Sequence[str] = (),
    titled: str = "",
    limit: int = MAX_ROWS,
) -> list[dict[str, str]]:
    names = who.fields(data, road)
    if data.key and data.key not in names:
        names = (data.key, *names)
    query = DatasetQuery(
        Viewer(who.person_id, who.ctx.can, STAFF),
        names,
        dict(filters or {}),
        None,
        limit,
        ids=tuple(ids),
        owners=tuple(owners),
        titled=titled,
        road=road,
    )
    page = data.reader.page(who.ctx.db, TenantScope(who.ctx.tenant_id), query)
    return [
        {n: "" if row.get(n) is None else str(row.get(n)) for n in names}
        for row in page.rows
    ]


def _search(who: Looker, data: Dataset, given: Mapping[str, Any]) -> Any:
    declared = {f.name for f in data.filters}
    if data.code not in who.free:  # a filter would tell what a field says
        declared -= {c.name for c in data.columns if c.free_text}
    filters: dict[str, str] = {}
    for name, value in (given.get("filters") or {}).items():
        if (
            name not in declared
            or NEVER_FIELD.search(name)
            or looks_sensitive(name)
            or not all(who.ctx.can(r) for r in data.filter_rights(name))
        ):
            return {"refused": f"no filter {name}"}
        filters[name] = str(value)
    words = str(given.get("words") or "")[:100]
    # Searching a title is allowed only where the title may be read.
    if words and not set(data.named_by) <= set(who.fields(data, Use.LIST)):
        return {"refused": "this data cannot be searched by words"}
    return {"rows": _rows(who, data, Use.LIST, filters=filters, titled=words)}


def read_record(who: Looker, code: str, record_id: str) -> list[dict[str, str]]:
    data = who.data.get(code)
    if data is None or data.key is None:
        return []
    return _rows(who, data, Use.PAGE, ids=(record_id,))


def around(who: Looker, code: str, record_id: str) -> dict[str, Any]:
    """A record with the released lists that are its lines (messages, entries)."""
    record = read_record(who, code, record_id)
    if not record:
        return {}
    found: dict[str, Any] = {code: record}
    for data in who.data.values():
        if data.lines_of and data.lines_of.dataset == code:
            found[data.code] = _rows(
                who, data, Use.LIST, owners=(record_id,), limit=MAX_LINES
            )
            continue
        # Records that link back to this one (the messages of a conversation).
        link = next(
            (
                c.name
                for c in data.columns
                if c.record == code and c.name in {f.name for f in data.filters}
            ),
            None,
        )
        if link and data.code != code:
            found[data.code] = _rows(
                who, data, Use.LIST, filters={link: record_id}, limit=MAX_LINES
            )
    return found


@dataclass(frozen=True, slots=True)
class Done:
    result: str
    looked_at: str = ""
    proposal: dict[str, str] | None = None


def as_data(value: Any) -> str:
    """What goes back to the model: data, cut to a size that is said."""
    text = json.dumps(value, ensure_ascii=False)
    if len(text) > MAX_RESULT:
        return text[:MAX_RESULT] + " (cut off)"
    return text


def _propose(who: Looker, code: str, given: Mapping[str, Any]) -> Done:
    record_id = str(given.get("id") or "")
    action = str(given.get("action") or "")
    model = model_of(code)
    if model is None or not read_record(who, code, record_id):
        return Done(as_data({"refused": "no such record or action"}))
    offer = next(
        (
            o
            for o in offers(who.ctx, model, UUID(record_id))
            if o.code == action and o.why_not is None
        ),
        None,
    )
    if offer is None:
        return Done(as_data({"refused": "that cannot be done now"}), code)
    proposal = {
        "record": code,
        "id": record_id,
        "action": action,
        "label": offer.label,
        "reason": str(given.get("reason") or "")[:500],
    }
    return Done(as_data({"proposed": "the person will decide"}), code, proposal)


def run(who: Looker, name: str, given: Mapping[str, Any]) -> Done:
    """Carry out one look-up the model asked for, checked outside the model."""
    code = str(given.get("record") or "")
    data = who.data.get(code)
    if data is None:
        return Done(as_data({"refused": "that data is not open to you"}))
    try:
        if name == "search":
            return Done(as_data(_search(who, data, given)), code)
        if name == "read":
            rows = read_record(who, code, str(given.get("id") or ""))
            return Done(as_data({"rows": rows}), code)
        if name == "propose_action":
            return _propose(who, code, given)
    except Exception as exc:  # a reader's refusal is an answer, not a fault
        return Done(as_data({"refused": type(exc).__name__}), code)
    return Done(as_data({"refused": "no such tool"}))


__all__ = [
    "Done",
    "Looker",
    "around",
    "as_data",
    "declarations",
    "fields",
    "looker",
    "model_of",
    "read_record",
    "released",
    "run",
    "sharable",
    "what_leaves",
]
