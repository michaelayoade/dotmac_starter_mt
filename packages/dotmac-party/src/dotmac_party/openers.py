"""Which records make a person or company visible, and who may change it.

A module that points at a party declares an :class:`Opener` in the extension
point ``party.openers``. The party names none of them. A declaration is also
kept in the database, so a module that is no longer loaded still counts while
it holds running records.

The one rule: a party's data is changed by somebody with the change right of
the record it is opened through, and every other running record that points to
the party counts too. Whatever cannot be read refuses.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.dataset_query import company_today, for_company
from dotmac_kernel.models import Base, Party, PortalAccess
from dotmac_kernel.role_rights import is_super_administrator
from sqlalchemy.orm import Session

from dotmac_party.contracts import (
    PartyChangeRefused,
    PartyInvariantError,
    PartyNotFound,
)
from dotmac_party.models import CompanyContact, OpenerRegistration

#: The right to see every person and company, whatever opens them.
SEE_ALL: Final = "party.see_all"

OPENERS_POINT: Final = "party.openers"
#: ``(db, tenant_id, party_id)`` when a phone, e-mail or person behind records
#: changes, so that an owner can withdraw what was given to the old one.
CHANGED_POINT: Final = "party.contact_changed"
#: ``(db, tenant_id, party_id)`` when the name of a person or company changes, so
#: that whoever shows a copy of it follows. Not for papers already issued.
RENAMED_POINT: Final = "party.renamed"
#: ``(db, tenant_id, keep_id, drop_id)`` inside a merge, for what is not a plain
#: move of a party id (portal access, which must not add up).
MERGED_POINT: Final = "party.merged"
#: ``(db, tenant_id, party_id) -> [words]`` before one is retired: what a module
#: still finds standing that no column alone says (money owed).
RETIRING_POINT: Final = "party.retiring"
#: ``(db, tenant_id, company_party_id, person_party_id)`` when a company's
#: contact ends, so that what was given through it ends too.
CONTACT_ENDED_POINT: Final = "party.company_contact_ended"
#: A party with a sign-in address is a user: its own road changes it.
USERS_RIGHT: Final = "Change users"
#: Records whose person may be chosen by name, and nothing more (`Named`).
NAMES_POINT: Final = "party.names"
#: Not an opener: the company contact a way of theirs is read and changed
#: through, where no record of the person's own says more (D-1433). Only the
#: phones and e-mails accept it; every other road refuses it as unreadable.
COMPANY_CONTACT: Final = "party.company_contact"
CONTACTS_READ: Final = "party.company_contact.read"
CONTACTS_CHANGE: Final = "party.company_contact.change"


@dataclass(frozen=True, slots=True)
class Opener:
    code: str
    #: Where the records are, and the column that holds the party id.
    schema: str
    table: str
    party_column: str
    #: A record no longer runs when this column, read as text, is one of these.
    state_column: str
    ended: tuple[str, ...]
    read_right: str
    change_right: str
    #: Empty: identity details are never seen through this record.
    identity_right: str = ""
    #: The record is a customer or a customer's contact: the addresses of these
    #: are shown also to who may not see everybody (`address_scope`).
    customer: bool = False


@dataclass(frozen=True, slots=True)
class Named:
    """Records that make a person's or company's NAME choosable by staff: a
    colleague, or a supplier under contract.

    Not an :class:`Opener`, and never read as one: it counts in no opening, in
    no change of a party's data, in no identity detail, in no merge and shows
    no phone or e-mail."""

    code: str
    schema: str
    table: str
    party_column: str
    #: A record no longer counts when this column, read as text, is one of these.
    state_column: str
    ended: tuple[str, ...]
    #: Date columns: nor before the first day or past the last (a contract that
    #: runs out by itself). Empty: the state alone says.
    first_day_column: str = ""
    last_day_column: str = ""
    #: A named person's own phone is no company's, so no company contact's road
    #: leads to it (D-1433), except for who holds this right, the one that reads
    #: the records. Empty (colleagues): for nobody.
    read_right: str = ""


@dataclass(frozen=True, slots=True)
class ContactChanged:
    code: str
    run: Callable[[Session, UUID, UUID], None]


@dataclass(frozen=True, slots=True)
class Renamed:
    code: str
    run: Callable[[Session, UUID, UUID], None]


@dataclass(frozen=True, slots=True)
class Merged:
    """What a module does with its own records in a merge. ``run`` returns the
    ids of what it changed, by ``"moved|ended schema.table.column"``. ``lacked``
    names, with a count, the access of its own the merged person has and the
    kept one has not: the merge is refused while there is any."""

    code: str
    run: Callable[[Session, UUID, UUID, UUID], Mapping[str, list[str]] | None]
    lacked: Callable[[Session, UUID, UUID, UUID], list[tuple[str, int]]] | None = None
    #: For records no :class:`Opener` speaks for: merging somebody ``about``
    #: says has one, ended ones too, asks this right as well.
    right: str = ""
    about: Callable[[Session, UUID, UUID], bool] | None = None


@dataclass(frozen=True, slots=True)
class Retiring:
    code: str
    run: Callable[[Session, UUID, UUID], list[str]]


@dataclass(frozen=True, slots=True)
class ContactEnded:
    code: str
    run: Callable[[Session, UUID, UUID, UUID], None]


@dataclass(frozen=True, slots=True)
class Through:
    """The record the person is opened through."""

    opener: str
    record_id: UUID


def loaded_openers() -> dict[str, Opener]:
    return {o.code: o for o in active_contributions(OPENERS_POINT)}  # type: ignore[attr-defined]


def opening_rights() -> set[str]:
    """Every right the rules of this module ask about, for a page to look up:
    a command there is asked of the person with these codes."""
    try:
        found = loaded_openers().values()
        merging = active_contributions(MERGED_POINT)
        names = loaded_names()
    except ContributionError:  # nothing composed
        return set()
    return (
        {
            right
            for o in found
            for right in (o.read_right, o.change_right, o.identity_right)
            if right
        }
        | {m.right for m in merging if m.right}  # type: ignore[attr-defined]
        | {n.read_right for n in names if n.read_right}
        | {CONTACTS_READ, CONTACTS_CHANGE}
    )


#: What a ``can`` handed to this module may be asked with rights read from the
#: openers: the start check reads it (``dotmac_kernel.viewer_rights``).
asks_of_can = opening_rights


def loaded_names() -> tuple[Named, ...]:
    return active_contributions(NAMES_POINT)  # type: ignore[return-value]


def notify_changed(db: Session, tenant_id: UUID, party_id: UUID) -> None:
    for listener in active_contributions(CHANGED_POINT):
        listener.run(db, tenant_id, party_id)  # type: ignore[attr-defined]


def notify_renamed(db: Session, tenant_id: UUID, party_id: UUID) -> None:
    for listener in active_contributions(RENAMED_POINT):
        listener.run(db, tenant_id, party_id)  # type: ignore[attr-defined]


def notify_merged(
    db: Session, tenant_id: UUID, keep_id: UUID, drop_id: UUID
) -> dict[str, list[str]]:
    changed: dict[str, list[str]] = {}
    for listener in active_contributions(MERGED_POINT):
        found = listener.run(db, tenant_id, keep_id, drop_id)  # type: ignore[attr-defined]
        for key, ids in (found or {}).items():
            changed.setdefault(key, []).extend(ids)
    return changed


def access_lacked(
    db: Session, tenant_id: UUID, keep_id: UUID, drop_id: UUID
) -> list[tuple[str, int]]:
    return [
        found
        for listener in active_contributions(MERGED_POINT)
        if listener.lacked is not None  # type: ignore[attr-defined]
        for found in listener.lacked(db, tenant_id, keep_id, drop_id)  # type: ignore[attr-defined]
    ]


def standing_for_retire(db: Session, tenant_id: UUID, party_id: UUID) -> list[str]:
    return [
        said
        for listener in active_contributions(RETIRING_POINT)
        for said in listener.run(db, tenant_id, party_id)  # type: ignore[attr-defined]
    ]


def notify_contact_ended(
    db: Session, tenant_id: UUID, company_party_id: UUID, person_party_id: UUID
) -> None:
    for listener in active_contributions(CONTACT_ENDED_POINT):
        listener.run(db, tenant_id, company_party_id, person_party_id)  # type: ignore[attr-defined]


def table_of(opener: Any) -> sa.TableClause:
    return sa.table(
        opener.table,
        sa.column("id"),
        sa.column("tenant_id"),
        sa.column(opener.party_column),
        sa.column(opener.state_column),
        schema=opener.schema,
    )


def class_of(schema: str | None, name: str) -> Any:
    """The mapped class of a composed module's table. Its module's models are
    loaded with it, so none found is a wrong declaration."""
    for mapper in Base.registry.mappers:
        table = mapper.local_table
        if (table.schema, table.name) == (schema, name):
            return mapper.class_
    raise PartyInvariantError(f"{schema}.{name}: no class holds its records")


def running(opener: Any, tenant_id: UUID) -> sa.Select[Any]:
    """``(record id, party id)`` of the running records. The company's day is
    filled by whoever runs it: `_now_running`."""
    table = table_of(opener)
    ended = list(opener.ended)
    dated = []
    for name, within in (
        (getattr(opener, "first_day_column", ""), sa.sql.operators.le),
        (getattr(opener, "last_day_column", ""), sa.sql.operators.ge),
    ):
        if name:
            dated.append(within(sa.column(name, sa.Date()), company_today()))
    return sa.select(table.c.id, table.c[opener.party_column]).where(
        table.c.tenant_id == tenant_id,
        sa.cast(table.c[opener.state_column], sa.String).not_in(ended),
        *dated,
    )


def _now_running(db: Session, opener: Any, tenant_id: UUID) -> sa.Select[Any]:
    """`running` as of the company's day."""
    found: sa.Select[Any] = for_company(running(opener, tenant_id), db, tenant_id)
    return found


def remember(db: Session, tenant_id: UUID) -> None:
    """Keep every loaded opener's declaration for when its module is gone."""
    held = set(
        db.scalars(
            sa.select(OpenerRegistration.code).where(
                OpenerRegistration.tenant_id == tenant_id
            )
        )
    )
    for code, o in loaded_openers().items():
        if code not in held:
            db.add(
                OpenerRegistration(
                    tenant_id=tenant_id,
                    code=code,
                    schema_name=o.schema,
                    table_name=o.table,
                    party_column=o.party_column,
                    state_column=o.state_column,
                    ended=",".join(o.ended),
                    change_right=o.change_right,
                )
            )
    db.flush()


@dataclass(frozen=True, slots=True)
class _Kept:
    code: str
    schema: str
    table: str
    party_column: str
    state_column: str
    ended: tuple[str, ...]


def unloaded(db: Session, tenant_id: UUID) -> tuple[tuple[Any, str], ...]:
    """Registered openers whose module is not loaded, with their change right."""
    loaded = loaded_openers()
    rows = db.scalars(
        sa.select(OpenerRegistration).where(OpenerRegistration.tenant_id == tenant_id)
    )
    return tuple(
        (
            _Kept(
                r.code,
                r.schema_name,
                r.table_name,
                r.party_column,
                r.state_column,
                tuple(r.ended.split(",")),
            ),
            r.change_right,
        )
        for r in rows
        if r.code not in loaded
    )


def opening(db: Session, tenant_id: UUID, party_id: UUID) -> list[Opener]:
    """The loaded openers with a running record for this party."""
    out = []
    for o in loaded_openers().values():
        found = _now_running(db, o, tenant_id).subquery()
        if db.execute(
            sa.select(found.c.id).where(found.c[o.party_column] == party_id).limit(1)
        ).first():
            out.append(o)
    return out


def visible_parties(
    db: Session, tenant_id: UUID, can: Callable[[str], bool]
) -> set[UUID]:
    """Parties behind a running record the person may see. Nothing else exists
    for them."""
    out: set[UUID] = set()
    for o in loaded_openers().values():
        if can(o.read_right):
            out.update(
                row[1] for row in db.execute(_now_running(db, o, tenant_id)) if row[1]
            )
    return out


def contact_people(
    db: Session, tenant_id: UUID, can: Callable[[str], bool]
) -> dict[UUID, UUID]:
    """``{person: contact}`` for the active contacts of companies whose records
    the person asking may see, less everybody who has a running record that
    they may not see."""
    if not can(CONTACTS_READ):
        return {}
    companies = visible_parties(db, tenant_id, can)
    found: dict[UUID, UUID] = {
        person: contact
        for contact, person in db.execute(
            sa.select(CompanyContact.id, CompanyContact.person_party_id).where(
                CompanyContact.tenant_id == tenant_id,
                CompanyContact.active.is_(True),
                CompanyContact.company_party_id.in_(companies),
            )
        )
    }
    if not found:
        return {}
    for o in loaded_openers().values():
        if not can(o.read_right):
            for row in db.execute(_now_running(db, o, tenant_id)):
                found.pop(row[1], None)
    # nor somebody only named: their own phone is no company's, unless the
    # person asking reads the very records that name them
    for named in loaded_names():
        if named.read_right and can(named.read_right):
            continue
        for row in db.execute(_now_running(db, named, tenant_id)):
            found.pop(row[1], None)
    # a record of a module that is not there is one nobody may see
    for kept, _right in unloaded(db, tenant_id):
        try:
            with db.begin_nested():
                for row in db.execute(_now_running(db, kept, tenant_id)):
                    found.pop(row[1], None)
        except sa.exc.SQLAlchemyError:
            return {}
    return found


def require_way_change(
    db: Session,
    *,
    scope: TenantScope,
    party_id: UUID,
    through: Through,
    can: Callable[[str], bool],
) -> Party:
    """`require_change` for a phone or e-mail, which a company contact's may
    also go through (D-1433). Somebody who signs in is never changed this way:
    no address they sign in with is touched by it."""
    if through.opener != COMPANY_CONTACT:
        return require_change(
            db, scope=scope, party_id=party_id, through=through, can=can
        )
    tenant_id = scope.tenant_id
    if not can(CONTACTS_CHANGE):
        raise PartyChangeRefused((CONTACTS_CHANGE,))
    party = locked_party(db, tenant_id, party_id)
    if contact_people(db, tenant_id, can).get(party_id) is None:
        raise PartyNotFound("this person or company was not found")
    signs_in = db.scalar(
        sa.select(PortalAccess.id)
        .where(
            PortalAccess.tenant_id == tenant_id,
            PortalAccess.party_id == party_id,
            PortalAccess.is_active.is_(True),
        )
        .limit(1)
    )
    remember(db, tenant_id)
    missing = missing_rights(db, tenant_id, party_id, can)
    if party.email is not None or signs_in is not None:
        missing.append(USERS_RIGHT)
    if missing:
        raise PartyChangeRefused(tuple(missing))
    return party


def locked_party(db: Session, tenant_id: UUID, party_id: UUID) -> Party:
    party = db.scalar(
        sa.select(Party)
        .where(Party.tenant_id == tenant_id, Party.id == party_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if party is None:
        raise PartyNotFound("this person or company was not found")
    return party


def missing_rights(
    db: Session, tenant_id: UUID, party_id: UUID, can: Callable[[str], bool]
) -> list[str]:
    """The rights a change of this party still asks of the person. Never which
    record, how many or which number."""
    needed = {o.change_right for o in opening(db, tenant_id, party_id)}
    for kept, right in unloaded(db, tenant_id):
        found = _now_running(db, kept, tenant_id).subquery()
        try:
            with db.begin_nested():
                holds = db.execute(
                    sa.select(found.c.id)
                    .where(found.c[kept.party_column] == party_id)
                    .limit(1)
                ).first()
        except sa.exc.SQLAlchemyError:
            raise PartyChangeRefused(("unreadable",)) from None
        if holds:
            # nobody can be asked about a record of a module that is not there
            needed.add(f"module:{right}")
    return sorted(r for r in needed if r.startswith("module:") or not can(r))


def missing_to_merge(
    db: Session,
    tenant_id: UUID,
    party_ids: tuple[UUID, ...],
    can: Callable[[str], bool],
) -> list[str]:
    """The rights a merge of these still asks of the person: those of a change,
    and those of the records a module speaks for only in a merge."""
    missing = {
        right
        for party_id in party_ids
        for right in missing_rights(db, tenant_id, party_id, can)
    }
    for listener in active_contributions(MERGED_POINT):
        if listener.about is None or can(listener.right):  # type: ignore[attr-defined]
            continue
        if any(listener.about(db, tenant_id, p) for p in party_ids):  # type: ignore[attr-defined]
            missing.add(listener.right)  # type: ignore[attr-defined]
    return sorted(missing)


def require_change(
    db: Session,
    *,
    scope: TenantScope,
    party_id: UUID,
    through: Through,
    can: Callable[[str], bool],
) -> Party:
    """Lock the party and refuse unless the change is allowed. Every road that
    writes a party's data calls this inside its transaction."""
    tenant_id = scope.tenant_id
    opener = loaded_openers().get(through.opener)
    if opener is None:
        raise PartyChangeRefused(("unreadable",))
    if not can(opener.change_right):
        raise PartyChangeRefused((opener.change_right,))
    party = locked_party(db, tenant_id, party_id)
    found = _now_running(db, opener, tenant_id).subquery()
    if not db.execute(
        sa.select(found.c.id).where(
            found.c.id == through.record_id,
            found.c[opener.party_column] == party_id,
        )
    ).first():
        raise PartyNotFound("this person or company was not found")
    remember(db, tenant_id)
    missing = missing_rights(db, tenant_id, party_id, can)
    if party.email is not None:
        missing.append(USERS_RIGHT)
    if missing:
        raise PartyChangeRefused(tuple(missing))
    return party


def through_any(
    db: Session, tenant_id: UUID, party_id: UUID, can: Callable[[str], bool]
) -> Through:
    """A running record of this person or company that the actor may change:
    what a change made from Party's own lists goes through."""
    for opener in loaded_openers().values():
        if not can(opener.change_right):
            continue
        found = _now_running(db, opener, tenant_id).subquery()
        record = db.scalar(
            sa.select(found.c.id)
            .where(found.c[opener.party_column] == party_id)
            .limit(1)
        )
        if record is not None:
            return Through(opener.code, record)
    if can(CONTACTS_CHANGE) and (
        contact := contact_people(db, tenant_id, can).get(party_id)
    ):
        return Through(COMPANY_CONTACT, contact)
    raise PartyChangeRefused(("record",))


def identity_visible(
    db: Session,
    tenant_id: UUID,
    party_ids: set[UUID],
    can: Callable[[str], bool],
    *,
    person: UUID | None = None,
) -> set[UUID]:
    """Of ``party_ids``, those whose identity details may be READ. The running
    records that open them say it; with none running, the closed ones do, under
    the same rights. A Super administrator reads every one. Writing is
    :func:`identity_rights`: running records only."""
    if person is not None and is_super_administrator(db, tenant_id, person):
        return set(party_ids)
    opened: set[UUID] = set()
    closed: set[UUID] = set()
    left = set(party_ids)
    for ended_too in (False, True):
        for o in loaded_openers().values():
            if not o.identity_right or not left:
                continue
            if ended_too:
                table = table_of(o)
                found = (
                    sa.select(table.c.id, table.c[o.party_column])
                    .where(table.c.tenant_id == tenant_id)
                    .subquery()
                )
            else:
                found = _now_running(db, o, tenant_id).subquery()
            column = found.c[o.party_column]
            ids = set(db.scalars(sa.select(column).where(column.in_(left))))
            (opened if can(o.identity_right) else closed).update(ids)
        left -= opened | closed
    return opened - closed


def identity_barred(
    db: Session, tenant_id: UUID, party_id: UUID, can: Callable[[str], bool]
) -> bool:
    """A running record opens this person under a right the actor lacks. For a
    module that keeps its own right to one detail of the people it records."""
    return any(
        o.identity_right and not can(o.identity_right)
        for o in opening(db, tenant_id, party_id)
    )


def identity_rights(
    db: Session, tenant_id: UUID, party_id: UUID, can: Callable[[str], bool]
) -> None:
    """Identity details: at least one running record that opens them, and the
    right for every such record. A contact opens none."""
    needed = {
        o.identity_right for o in opening(db, tenant_id, party_id) if o.identity_right
    }
    missing = sorted(r for r in needed if not can(r))
    if missing or not needed:
        raise PartyChangeRefused(tuple(missing) or ("identity",))


__all__ = [
    "SEE_ALL",
    "CHANGED_POINT",
    "RENAMED_POINT",
    "Renamed",
    "notify_renamed",
    "MERGED_POINT",
    "Merged",
    "NAMES_POINT",
    "Named",
    "OPENERS_POINT",
    "RETIRING_POINT",
    "USERS_RIGHT",
    "ContactChanged",
    "Opener",
    "Retiring",
    "Through",
    "identity_barred",
    "identity_rights",
    "identity_visible",
    "loaded_names",
    "loaded_openers",
    "missing_rights",
    "missing_to_merge",
    "notify_changed",
    "opening",
    "remember",
    "require_change",
    "running",
    "through_any",
    "table_of",
    "unloaded",
    "visible_parties",
]
