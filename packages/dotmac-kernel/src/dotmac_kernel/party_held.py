"""Who still holds a person or company: one rule, for putting two together and
for retiring one.

Every column in any module that names one says, beside the column, one of::

    says(Model.column, moves("customer"))              moves in a merge
    says(Model.column, by_hook("portal sign-in"))      a merge hook of the module
    says(Model.column, holds("expense claim", "status = 'draft'"))
    says(Model.column, ignored("who it was, kept as it was"))

The condition is what still counts (empty: every row). A column that says
nothing holds, with any row: nothing is left behind unseen. Columns ending
``_by``, ``_by_id`` or ``_by_party_id`` say who did something and hold nobody.
A module composed out keeps its tables: their columns are found in the
database and, saying nothing, hold.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import outside_links_of
from dotmac_kernel.models import Base

_KEY: Final = "party_held"
_NAMED: Final = re.compile(
    r"(^|_)(party|person)(_id|_ref|_reference)?$|"
    r"^(supplier|customer|counterparty|referrer|subject|holder|borrower|"
    r"claimant|custodian)(_id|_ref|_reference)?$|_person$|"
    r"^(about_id|assignee_id|assigned_to_id|employee_ref|worker_reference|"
    r"current_assignee_id|assigned_to|member_id|member_ref|lead_reference|"
    r"fallback_approver|responsible_officer|owner_id|maker_id|principal_ref|"
    r"requester_ref|beneficiary_ref|subject_opaque_id|"
    r"(from_|to_|last_assigned_)?agent_reference)$"
)
_WHO_DID: Final = ("_by", "_by_id", "_by_party_id")
_PARTY_TABLES: Final = ("parties", "party_persons", "party_organizations")


@dataclass(frozen=True, slots=True)
class Says:
    #: "moves", "hook", "holds" or "ignored"
    merge: str
    #: What it is, in words; for "ignored", why.
    noun: str
    #: A condition on the table's columns: the rows that still count.
    open: str = ""
    #: A merge is held by every row, not only by the open ones.
    merge_any: bool = False
    #: A merge's own condition, where it differs from retiring.
    in_merge: str = ""
    #: A row the kept one already has in its own name stays, as history.
    keeps_one: bool = False


def moves(
    noun: str, open: str = "", *, in_merge: str = "", keeps_one: bool = False
) -> Says:
    """``open``: what holds a retiring. ``in_merge``: the rows a merge moves,
    all where empty; the others stay as history."""
    return Says("moves", noun, open, False, in_merge, keeps_one)


def by_hook(noun: str, open: str = "") -> Says:
    return Says("hook", noun, open)


def holds(
    noun: str, open: str = "", *, merge_any: bool = False, in_merge: str = ""
) -> Says:
    return Says("holds", noun, open, merge_any, in_merge)


def ignored(why: str) -> Says:
    return Says("ignored", why)


def says(column: Any, said: Says) -> None:
    """``column`` is the mapped attribute or the table's column."""
    prop = getattr(column, "property", None)
    (prop.columns[0] if prop is not None else column).info[_KEY] = said


@dataclass(frozen=True, slots=True)
class _Column:
    schema: str | None
    table: str
    column: str
    text: bool
    said: Says | None


def _never_a_party(column: sa.Column[Any]) -> bool:
    """The database keys it to a table that is no person or company."""
    keys = [
        key.target_fullname.split(".")[-2]
        for key in column.foreign_keys
        if not key.target_fullname.endswith("tenant_id")
    ]
    return bool(keys) and not any(
        name == "parties" or name.startswith("party_") for name in keys
    )


def _names_a_party(column: sa.Column[Any], declared: set[str]) -> bool:
    if column.name == "tenant_id" or _never_a_party(column):
        return False
    if _KEY in column.info:
        return True
    if column.name.endswith(_WHO_DID):
        return False
    if any(
        key.column.table.name in _PARTY_TABLES
        for key in column.foreign_keys
        if key.column.name != "tenant_id"
    ):
        return True
    return column.name in declared or _NAMED.search(column.name) is not None


def _linked(table: sa.Table) -> set[str]:
    """What a definition declares as a link to a person or company."""
    return {
        name
        for name, link in outside_links_of(table).items()
        if (link.module, link.kind) == ("kernel", "party")
    }


def _declared() -> Iterable[_Column]:
    for table in list(Base.metadata.tables.values()):
        if "tenant_id" not in table.c or table.name in _PARTY_TABLES:
            continue
        declared = _linked(table)
        for column in table.columns:
            # what is said of a column counts, whatever its name
            if column.info.get(_KEY) is None and not (
                _names_a_party(column, declared) and not column.name.endswith(_WHO_DID)
            ):
                continue
            if isinstance(column.type, sa.Uuid):
                text = False
            elif isinstance(column.type, sa.String):
                text = True
            else:
                continue
            yield _Column(
                table.schema,
                table.name,
                column.name,
                text,
                column.info.get(_KEY) or _KERNEL.get((table.name, column.name)),
            )


def silent() -> list[str]:
    """``table.column`` of everything that names a person or company and says
    nothing: each of them holds. Told at the start, so nobody forgets."""
    return sorted(
        f"{c.schema or 'public'}.{c.table}.{c.column}"
        for c in _declared()
        if c.said is None
    )


def movable() -> list[tuple[str | None, str, str, Says]]:
    """``(schema, table, column, said)`` of what a merge moves row by row."""
    return sorted(
        (
            (c.schema, c.table, c.column, c.said)
            for c in _declared()
            if c.said is not None and c.said.merge == "moves"
        ),
        key=lambda one: one[:3].__repr__(),
    )


#: Tables of the database that name a party, whether their module is composed
#: or not. ``quote_ident`` keeps the names what they are.
_IN_DATABASE: Final = sa.text(
    "SELECT c.table_schema, c.table_name, c.column_name, c.data_type "
    "FROM information_schema.columns c "
    "JOIN information_schema.columns t ON t.table_schema = c.table_schema "
    "AND t.table_name = c.table_name AND t.column_name = 'tenant_id' "
    "WHERE (c.table_schema = 'public' OR left(c.table_schema, 4) = 'mod_') "
    "AND has_column_privilege(quote_ident(c.table_schema) || '.' || "
    "quote_ident(c.table_name), c.column_name, 'SELECT')"
)


def _left_behind(rows: Iterable[Any], known: set[tuple[str, str]]) -> Iterable[_Column]:
    """Of the database's tables, those no composed module declares."""
    for schema, table, column, kind in rows:
        if (schema, table) in known or column.endswith(_WHO_DID):
            continue
        if table in _PARTY_TABLES or _NAMED.search(column) is None:
            continue
        if kind == "uuid":
            yield _Column(schema, table, column, False, None)
        elif kind in ("text", "character varying"):
            yield _Column(schema, table, column, True, None)


def _named_columns(db: Session) -> Iterable[_Column]:
    """Every column that may name a person, of the tables that are there."""
    rows = list(db.execute(_IN_DATABASE))
    # only what is there: a class may be loaded whose module is not composed
    there = {(schema, table) for schema, table, *_ in rows}
    declared = [c for c in _declared() if (c.schema or "public", c.table) in there]
    known = {(c.schema or "public", c.table) for c in _declared_tables()}
    return [*declared, *_left_behind(rows, known)]


def _condition(db: Session, tenant_id: UUID, said: str) -> sa.TextClause:
    """A declared condition. ``:today`` in it is the company's day."""
    clause = sa.text(f"({said})")
    if ":today" not in said:
        return clause
    return clause.bindparams(today=company_day(db, tenant_id, datetime.now(UTC)))


def _count(
    db: Session, tenant_id: UUID, c: _Column, party_id: UUID, only: str = ""
) -> int:
    table = sa.table(
        c.table, sa.column("tenant_id"), sa.column(c.column), schema=c.schema
    )
    where = [
        table.c.tenant_id == tenant_id,
        table.c[c.column] == (str(party_id) if c.text else party_id),
    ]
    if only:
        where.append(_condition(db, tenant_id, only))
    found = db.scalar(sa.select(sa.func.count()).select_from(table).where(*where))
    return int(found or 0)


def _noun(c: _Column) -> str:
    return c.said.noun if c.said else f"record of {c.table.replace('_', ' ')}"


def _stops_merge(said: Says | None) -> str:
    """The condition under which a row of a held column stops a merge."""
    if said is None or said.merge_any:
        return ""
    return said.in_merge or said.open


def holding(
    db: Session, *, tenant_id: UUID, party_id: UUID, merging: bool = False
) -> list[str]:
    """What still holds them: the kind and how many, never a record's name,
    since who asks may not read it. Empty when nothing does. ``merging``: what
    a merge moves is left out."""
    found: dict[str, int] = {}
    for c in _named_columns(db):
        said = c.said
        if said is not None and (
            said.merge == "ignored" or (merging and said.merge in ("moves", "hook"))
        ):
            continue
        only = _stops_merge(said) if merging else (said.open if said else "")
        if count := _count(db, tenant_id, c, party_id, only):
            noun = _noun(c)
            found[noun] = found.get(noun, 0) + count
    return [f"{noun} ({count})" for noun, count in sorted(found.items())]


#: What a merge does with a row, as `foreseen` says it.
MOVES: Final = "moves"
OWN_RULE: Final = "own rule"
STAYS: Final = "stays"
STOPS: Final = "stops"


def foreseen(
    db: Session, *, tenant_id: UUID, party_id: UUID
) -> list[tuple[str, str, int]]:
    """What a merge of this one away would do: ``(what happens, sort, how
    many)``. Counts only. What stays is one figure with no sort."""
    found: dict[tuple[str, str], int] = {}

    def add(fate: str, noun: str, count: int) -> None:
        if count > 0:
            found[fate, noun] = found.get((fate, noun), 0) + count

    for c in _named_columns(db):
        said = c.said
        every = _count(db, tenant_id, c, party_id)
        if not every:
            continue
        if said is not None and said.merge == "ignored":
            add(STAYS, "", every)
        elif said is not None and said.merge == "hook":
            add(OWN_RULE, said.noun, every)
        else:
            moving = said is not None and said.merge == "moves"
            only = said.in_merge if said and moving else _stops_merge(said)
            some = _count(db, tenant_id, c, party_id, only) if only else every
            add(MOVES if moving else STOPS, _noun(c), some)
            add(STAYS, "", every - some)
    return [(fate, noun, n) for (fate, noun), n in sorted(found.items())]


def tied(
    db: Session, *, tenant_id: UUID, party_ids: Iterable[UUID]
) -> dict[UUID, list[tuple[str, int]]]:
    """Of the declared ``holds`` only, for many people at once: the sort and how
    many open ones each has. For a page that shows what is left and stops
    nobody; a column that says nothing is history here, not a tie."""
    wanted = list(party_ids)
    if not wanted:
        return {}
    there = {(schema, table) for schema, table, *_ in db.execute(_IN_DATABASE)}
    found: dict[UUID, dict[str, int]] = {}
    for c in _declared():
        said = c.said
        if (
            said is None
            or said.merge != "holds"
            or (c.schema or "public", c.table) not in there
        ):
            continue
        kind: Any = sa.String() if c.text else sa.Uuid()
        named = sa.column(c.column, kind)
        table = sa.table(c.table, sa.column("tenant_id"), named, schema=c.schema)
        keys = {(str(p) if c.text else p): p for p in wanted}
        query = (
            sa.select(table.c[c.column], sa.func.count())
            .where(table.c.tenant_id == tenant_id, table.c[c.column].in_(list(keys)))
            .group_by(table.c[c.column])
        )
        if said.open:
            query = query.where(_condition(db, tenant_id, said.open))
        for key, count in db.execute(query):
            sorts = found.setdefault(keys[key], {})
            sorts[said.noun] = sorts.get(said.noun, 0) + count
    return {person: sorted(sorts.items()) for person, sorts in found.items()}


def _declared_tables() -> Iterable[_Column]:
    """Every composed table, so that only the others are read from the database."""
    for table in list(Base.metadata.tables.values()):
        yield _Column(table.schema, table.name, "", False, None)


_HISTORY: Final = ignored("kept as it was")

#: The kernel's own, by table and column.
_KERNEL: Final[dict[tuple[str, str], Says]] = {
    ("audit_events", "actor_party_id"): _HISTORY,
    ("communication_suppressions", "party_id"): ignored("a no stays with its address"),
    ("party_role_grants", "party_id"): holds("role"),
    ("party_role_grant_history", "party_id"): _HISTORY,
    ("auth_push_addresses", "party_id"): ignored("a device signs in anew"),
    ("user_credentials", "party_id"): holds("sign-in"),
    ("auth_sessions", "party_id"): ignored("sessions end with the person"),
    ("one_time_links", "party_id"): ignored("a link ends with the person"),
    ("page_drafts", "party_id"): ignored("an unsaved page"),
    ("external_sign_in_states", "party_id"): ignored("a sign-in on its way"),
    ("external_sign_in_states", "subject"): ignored("the provider's own name"),
    ("access_holds", "party_id"): by_hook("access hold"),
    ("second_factors", "party_id"): ignored("goes with its sign-in"),
    ("second_step_tickets", "party_id"): ignored("goes with its sign-in"),
    ("second_step_devices", "party_id"): ignored("goes with its sign-in"),
    ("portal_accesses", "party_id"): by_hook("portal sign-in", "is_active"),
    ("portal_sessions", "party_id"): ignored("goes with its sign-in"),
    ("portal_second_factors", "party_id"): ignored("goes with its sign-in"),
    ("portal_links", "party_id"): ignored("goes with its sign-in"),
    ("external_identity_bindings", "party_id"): holds("outside sign-in", "is_active"),
    ("external_identity_bindings", "subject"): ignored("the outside sign-in's word"),
    ("communication_dispatches", "subject"): ignored("a subject line, not a person"),
}

__all__ = [
    "MOVES",
    "OWN_RULE",
    "STAYS",
    "STOPS",
    "Says",
    "by_hook",
    "foreseen",
    "holding",
    "holds",
    "ignored",
    "movable",
    "moves",
    "says",
    "silent",
    "tied",
]
