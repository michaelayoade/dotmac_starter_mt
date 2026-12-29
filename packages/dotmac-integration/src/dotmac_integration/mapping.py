"""Which record here is which record in the other app.

The two apps keep their own ids. For each connection this table says which of
ours belongs to which of theirs, per kind of record. The kind belongs to the
record and not to a list, so what one list established the next one knows.

Records are matched by id only, never by name, address or number. A link is
made and ended in the caller's transaction, so a record and its link are saved
together or not at all. Ended links stay as history. The database holds the two
rules: one live partner on each side, and no new link for an id whose record
was removed, unless a person with the right corrects it.

An organisation's only: the platform has no records to map.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.models import Base, uuid_pk
from dotmac_kernel.namespaces import schema_table_args
from sqlalchemy import Boolean, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_integration.models import SCHEMA, _organisation, _own
from dotmac_integration.operations import record_operation
from dotmac_integration.planes import PLATFORM, installations

CORRECT_PERMISSION: Final = "integration.mapping.correct"
MAPPING_AUDIT_ACTIONS: Final = ("record_link.corrected", "record_link.imported")
#: A module that owns one kind of record names the right that ties it
#: (`MappingOwner`): one entry a kind, two refuse the start.
OWNERS_POINT: Final = "integration.mapping_owners"


@dataclass(frozen=True, slots=True)
class MappingOwner:
    """Who may tie and untie records of ``kind``, besides whoever corrects
    every list. The right is declared here, never handed in by the caller."""

    kind: str
    right: str


_REMOVED_OWN: Final = "removed_own"
_REMOVED_OTHER: Final = "removed_other"
_CORRECTED: Final = "corrected"
_SIDES: Final = ("own", "other")
_LIVE = sa.text("ended_at IS NULL")


class RecordLink(Base):
    """One record of ours and its partner, from when until when."""

    __tablename__ = "tenant_record_links"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "id", name="uq_tenant_record_links_id"),
        _own(
            "tenant_record_links",
            "installation_id",
            "tenant_connector_installations",
            "installation",
        ),
        sa.Index(
            "uq_tenant_record_links_own",
            "tenant_id",
            "installation_id",
            "kind",
            "own_id",
            unique=True,
            postgresql_where=_LIVE,
            sqlite_where=_LIVE,
        ),
        sa.Index(
            "uq_tenant_record_links_other",
            "tenant_id",
            "installation_id",
            "kind",
            "other_id",
            unique=True,
            postgresql_where=_LIVE,
            sqlite_where=_LIVE,
        ),
        sa.Index(
            "ix_tenant_record_links_removed_own",
            "tenant_id",
            "installation_id",
            "kind",
            "own_id",
            postgresql_where=sa.text("ended_as = 'removed_own'"),
        ),
        sa.Index(
            "ix_tenant_record_links_removed_other",
            "tenant_id",
            "installation_id",
            "kind",
            "other_id",
            postgresql_where=sa.text("ended_as = 'removed_other'"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _organisation()
    installation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    kind: Mapped[str] = mapped_column(String(80), nullable=False)
    #: One of the two is empty only on the memory of a removal without a link.
    own_id: Mapped[str | None] = mapped_column(String(240), nullable=True)
    other_id: Mapped[str | None] = mapped_column(String(240), nullable=True)
    by_correction: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    linked_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    ended_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    ended_as: Mapped[str | None] = mapped_column(String(20), nullable=True)
    end_reason: Mapped[str | None] = mapped_column(String(240), nullable=True)
    ended_by: Mapped[str | None] = mapped_column(String(160), nullable=True)


class MappingError(RuntimeError):
    """A link could not be made or changed."""


class MappingConflict(MappingError):
    """One of the two already has another partner, or its record was removed."""


class MappingNotPermitted(MappingError):
    """Correcting a link needs the right of its own."""


@dataclass(frozen=True, slots=True)
class Conflict:
    """A pair that cannot be taken in, as it was given."""

    own_id: Any
    other_id: Any
    why: str


@dataclass(frozen=True, slots=True)
class ImportPreview:
    """What taking these pairs in would do."""

    new: tuple[tuple[str, str], ...]
    unchanged: tuple[tuple[str, str], ...]
    conflicts: tuple[Conflict, ...]


@dataclass(frozen=True, slots=True)
class _List:
    """One organisation's links of one kind on one connection."""

    tenant_id: UUID
    installation_id: UUID
    kind: str

    def where(self) -> tuple[Any, ...]:
        return (
            RecordLink.tenant_id == self.tenant_id,
            RecordLink.installation_id == self.installation_id,
            RecordLink.kind == self.kind,
        )


def _list(tenant_id: UUID, installation_id: UUID, kind: str) -> _List:
    if tenant_id is None or tenant_id == PLATFORM:
        raise MappingError("a link belongs to an organisation")
    return _List(tenant_id, installation_id, _text(kind, 80, "kind"))


def _text(value: object, limit: int, what: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise MappingError(f"the {what} must be text without surrounding spaces")
    if len(value) > limit:
        raise MappingError(f"the {what} exceeds {limit} characters")
    return value


def _column(side: str) -> Any:
    if side not in _SIDES:
        raise MappingError("side is 'own' or 'other'")
    return RecordLink.own_id if side == "own" else RecordLink.other_id


def _live(db: Any, held: _List, side: str, ids: Sequence[str]) -> list[RecordLink]:
    query = sa.select(RecordLink).where(
        *held.where(), RecordLink.ended_at.is_(None), _column(side).in_(ids)
    )
    return list(db.execute(query).scalars())


def _pair(row: RecordLink) -> tuple[str, str]:
    """The two ids of a live link; the database gives such a row both."""
    if row.own_id is None or row.other_id is None:
        raise MappingError("a link without both ids")
    return row.own_id, row.other_id


def _removed(db: Any, held: _List, side: str, ids: Sequence[str]) -> set[str]:
    ended = _REMOVED_OWN if side == "own" else _REMOVED_OTHER
    query = sa.select(_column(side)).where(
        *held.where(), RecordLink.ended_as == ended, _column(side).in_(ids)
    )
    return set(db.execute(query).scalars())


def link(
    db: Any,
    *,
    tenant_id: UUID,
    installation_id: UUID,
    kind: str,
    own_id: str,
    other_id: str,
) -> tuple[RecordLink, bool]:
    """Say that these two are one record. Returns `(link, is_new)`.

    The same pair again is the same link. Call it in the transaction that saves
    the record.

    :raises MappingConflict: either has another partner, or was removed.
    """
    held = _list(tenant_id, installation_id, kind)
    return _link(db, held, own_id, other_id, by_correction=False)


def _link(
    db: Any, held: _List, own_id: str, other_id: str, *, by_correction: bool
) -> tuple[RecordLink, bool]:
    from dotmac_kernel.transactions import conflict_savepoint
    from sqlalchemy.exc import IntegrityError

    own_id = _text(own_id, 240, "own id")
    other_id = _text(other_id, 240, "other id")
    existing = _live(db, held, "own", [own_id])
    if existing and existing[0].other_id == other_id:
        return existing[0], False
    row = RecordLink(
        tenant_id=held.tenant_id,
        installation_id=held.installation_id,
        kind=held.kind,
        own_id=own_id,
        other_id=other_id,
        by_correction=by_correction,
    )
    try:
        with conflict_savepoint(db):
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        reason = str(getattr(exc, "orig", exc))
        if "uq_tenant_record_links_own" in reason:
            winner = _live(db, held, "own", [own_id])
            if winner and winner[0].other_id == other_id:
                return winner[0], False
            raise MappingConflict("this record already has a partner") from None
        if "uq_tenant_record_links_other" in reason:
            winner = _live(db, held, "other", [other_id])
            if winner and winner[0].own_id == own_id:
                return winner[0], False
            raise MappingConflict("the other record already has a partner") from None
        if "record_link_removed" in reason:
            raise MappingConflict("a removed record takes no new link") from None
        raise
    return row, True


def _end(db: Any, row: RecordLink, ended_as: str, reason: str, by: str | None) -> None:
    row.ended_at = datetime.now(UTC)
    row.ended_as = ended_as
    row.end_reason = reason
    row.ended_by = by
    db.flush()


def _require_connection(db: Any, held: _List) -> None:
    if db.get(installations(held.tenant_id), held.installation_id) is None:
        raise MappingError("no such connection")


def record_removed(
    db: Any,
    *,
    tenant_id: UUID,
    installation_id: UUID,
    kind: str,
    side: str,
    record_id: str,
) -> bool:
    """A record was removed: its link ends and it takes no new one by itself.

    `side` says whose record it is. The removal is remembered also without a
    link. Returns whether there was a link to end. Call it in the transaction
    that removes the record.
    """
    held = _list(tenant_id, installation_id, kind)
    column = _column(side)
    record_id = _text(record_id, 240, "record id")
    ended = _REMOVED_OWN if side == "own" else _REMOVED_OTHER
    live = (
        sa.select(RecordLink)
        .where(*held.where(), RecordLink.ended_at.is_(None), column == record_id)
        .with_for_update()
    )
    row = db.execute(live).scalar_one_or_none()
    if row is None:
        if _removed(db, held, side, [record_id]):
            return False
        _require_connection(db, held)
        now = datetime.now(UTC)
        db.add(
            RecordLink(
                tenant_id=held.tenant_id,
                installation_id=held.installation_id,
                kind=held.kind,
                **{f"{side}_id": record_id},
                ended_at=now,
                ended_as=ended,
                end_reason="the record was removed",
            )
        )
        db.flush()
        # Writing that waited for a link being made just now; end that one too.
        row = db.execute(live).scalar_one_or_none()
        if row is None:
            return False
    _end(db, row, ended, "the record was removed", None)
    return True


def partners(
    db: Any,
    *,
    tenant_id: UUID,
    installation_id: UUID,
    kind: str,
    side: str,
    ids: Iterable[str],
) -> dict[str, str]:
    """The live partner of each of these ids of one side. `side="own"` gives the
    other app's id for ours, `side="other"` ours for theirs."""
    held = _list(tenant_id, installation_id, kind)
    rows = _live(db, held, side, list(ids))
    pairs = [_pair(row) for row in rows]
    if side == "own":
        return dict(pairs)
    return {other_id: own_id for own_id, other_id in pairs}


def unmapped(
    db: Any,
    *,
    tenant_id: UUID,
    installation_id: UUID,
    kind: str,
    side: str,
    ids: Iterable[str],
) -> tuple[str, ...]:
    """Those of these ids that have no live link, in the order given. The caller
    says which records exist; this table knows only links."""
    wanted = list(dict.fromkeys(ids))
    linked = partners(
        db,
        tenant_id=tenant_id,
        installation_id=installation_id,
        kind=kind,
        side=side,
        ids=wanted,
    )
    return tuple(i for i in wanted if i not in linked)


def lock_lists(db: Any, tenant_id: UUID, lists: Iterable[tuple[UUID, str]]) -> None:
    """Take these lists' locks now, always in one order, before a save that
    links or removes in several of them. Two such saves then wait in turn
    instead of blocking each other."""
    for installation_id, kind in sorted(set(lists), key=lambda i: (str(i[0]), i[1])):
        key = "/".join((str(tenant_id), str(installation_id), kind))
        db.execute(
            sa.select(sa.func.pg_advisory_xact_lock(sa.func.hashtextextended(key, 0)))
        )


def _owner_right(kind: str) -> str:
    try:
        owners = active_contributions(OWNERS_POINT)
    except ContributionError:  # nothing composed: no kind has an owner
        return ""
    return next((o.right for o in owners if o.kind == kind), "")  # type: ignore[attr-defined]


def _require_right(db: Any, tenant: Any, party: Any, kind: str = "") -> None:
    """``kind``: one record of that kind, whose owner may tie it too. Without
    it, the right to correct every list alone."""
    from dotmac_kernel.deps import authorize_party

    def holds(code: str) -> bool:
        return authorize_party(db, tenant=tenant, party=party, code=code)

    if not getattr(party, "read_only", False):
        if holds(CORRECT_PERMISSION):
            return
        if kind and (right := _owner_right(kind)) and holds(right):
            return
    raise MappingNotPermitted("this person may not correct record links")


def correct(
    db: Any,
    *,
    tenant: Any,
    party: Any,
    installation_id: UUID,
    kind: str,
    own_id: str,
    other_id: str | None,
    reason: str,
) -> RecordLink | None:
    """A person sets whom our record belongs to; `None` leaves it unlinked.

    Ends what stood in the way on either side, which stays as history, and
    writes one audit line. The only way to link a removed record again, for one
    that was brought back.

    :raises MappingNotPermitted: the person has not the right.
    """
    held = _list(tenant.id, installation_id, kind)
    _require_right(db, tenant, party, held.kind)
    stated = _text(reason.strip(), 240, "reason")
    own_id = _text(own_id, 240, "own id")
    if other_id is not None:
        other_id = _text(other_id, 240, "other id")
    _require_connection(db, held)
    before = {row.id: row for row in _live(db, held, "own", [own_id])}
    if other_id is not None:
        before |= {row.id: row for row in _live(db, held, "other", [other_id])}
    ended = [_pair(row) for row in before.values()]
    for row in before.values():
        _end(db, row, _CORRECTED, stated, str(party.id))
    made = None
    if other_id is not None:
        made, _ = _link(db, held, own_id, other_id, by_correction=True)
    record_operation(
        db,
        action="record_link.corrected",
        entity_type="record_link",
        entity_id=str(made.id) if made else None,
        tenant_id=held.tenant_id,
        details={
            "actor": str(party.id),
            "reason": stated,
            "connection": str(installation_id),
            "kind": held.kind,
            "own_id": own_id,
            "other_id": other_id,
            "ended": ended,
        },
    )
    return made


@dataclass(frozen=True, slots=True)
class Takeover:
    """One kind of record another connection to the same app holds links of."""

    old_id: UUID
    old_name: str
    kind: str
    preview: ImportPreview


def _live_pairs(
    db: Any, tenant_id: UUID, installation_id: UUID, kind: str
) -> list[tuple[str, str]]:
    held = _list(tenant_id, installation_id, kind)
    query = (
        sa.select(RecordLink)
        .where(*held.where(), RecordLink.ended_at.is_(None))
        .order_by(RecordLink.own_id)
    )
    return [_pair(row) for row in db.execute(query).scalars()]


def takeovers(db: Any, *, tenant_id: UUID, installation: Any) -> list[Takeover]:
    """The links other connections of the same kind hold that this one lacks.
    Changes nothing."""
    connected = installations(tenant_id)
    query = (
        sa.select(connected.id, connected.name, RecordLink.kind)
        .join(RecordLink, RecordLink.installation_id == connected.id)
        .where(
            connected.tenant_id == tenant_id,
            connected.id != installation.id,
            connected.connector_key == installation.connector_key,
            RecordLink.tenant_id == tenant_id,
            RecordLink.ended_at.is_(None),
        )
        .distinct()
        .order_by(connected.name, RecordLink.kind)
    )
    found = []
    for old_id, name, kind in db.execute(query).all():
        preview = preview_import(
            db,
            tenant_id=tenant_id,
            installation_id=installation.id,
            kind=kind,
            pairs=_live_pairs(db, tenant_id, old_id, kind),
        )
        if preview.new or preview.conflicts:
            found.append(Takeover(old_id, name, kind, preview))
    return found


def take_over(
    db: Any,
    *,
    tenant: Any,
    party: Any,
    installation: Any,
    old_id: UUID,
    kind: str,
) -> ImportPreview:
    """Copy the live links of one kind from another connection of the same
    kind of connector, all or nothing. The old ones stay as history. That both
    reach the same installation of the other app is the person's word: ids of
    another installation would tie strangers' records to ours.

    :raises MappingError: not such a connection, or a conflict.
    """
    connected = installations(tenant.id)
    old = db.execute(
        sa.select(connected.connector_key).where(
            connected.tenant_id == tenant.id, connected.id == old_id
        )
    ).scalar_one_or_none()
    if old != installation.connector_key or old_id == installation.id:
        raise MappingError("not another connection of the same kind")
    return import_links(
        db,
        tenant=tenant,
        party=party,
        installation_id=installation.id,
        kind=kind,
        pairs=_live_pairs(db, tenant.id, old_id, kind),
    )


def preview_import(
    db: Any,
    *,
    tenant_id: UUID,
    installation_id: UUID,
    kind: str,
    pairs: Iterable[tuple[str, str]],
) -> ImportPreview:
    """What taking in links an app already holds would do. Changes nothing."""
    held = _list(tenant_id, installation_id, kind)
    # In the order given; a pair said twice is judged once.
    judged: list[tuple[Any, Any, str | None]] = []
    given: set[tuple[str, str]] = set()
    for own_id, other_id in pairs:
        try:
            pair = _text(own_id, 240, "own id"), _text(other_id, 240, "other id")
        except MappingError as exc:
            judged.append((own_id, other_id, str(exc)))
            continue
        if pair not in given:
            given.add(pair)
            judged.append((*pair, None))
    owns = [a for a, _ in given]
    others = [b for _, b in given]
    by_own = dict(_pair(row) for row in _live(db, held, "own", owns))
    by_other = {b: a for a, b in map(_pair, _live(db, held, "other", others))}
    gone_own = _removed(db, held, "own", owns)
    gone_other = _removed(db, held, "other", others)
    new: list[tuple[str, str]] = []
    unchanged: list[tuple[str, str]] = []
    conflicts: list[Conflict] = []
    for own_id, other_id, why in judged:
        if why is not None:
            conflicts.append(Conflict(own_id, other_id, why))
            continue
        if by_own.get(own_id) == other_id:
            unchanged.append((own_id, other_id))
            continue
        if owns.count(own_id) > 1:
            why = "our id is given with two partners"
        if why is None and others.count(other_id) > 1:
            why = "the other id is given with two partners"
        if why is None and own_id in by_own:
            why = "our record already has another partner"
        if why is None and other_id in by_other:
            why = "the other record already has another partner"
        if why is None and (own_id in gone_own or other_id in gone_other):
            why = "one of the records was removed"
        if why is None:
            new.append((own_id, other_id))
        else:
            conflicts.append(Conflict(own_id, other_id, why))
    return ImportPreview(tuple(new), tuple(unchanged), tuple(conflicts))


def import_links(
    db: Any,
    *,
    tenant: Any,
    party: Any,
    installation_id: UUID,
    kind: str,
    pairs: Iterable[tuple[str, str]],
) -> ImportPreview:
    """Take the pairs in, all or nothing: with any conflict nothing is written.

    Judged again here, in the writing transaction, whatever a preview said.

    :raises MappingNotPermitted: the person has not the right.
    :raises MappingConflict: there is a conflict; see `preview_import`.
    """
    _require_right(db, tenant, party)
    found = preview_import(
        db,
        tenant_id=tenant.id,
        installation_id=installation_id,
        kind=kind,
        pairs=pairs,
    )
    if found.conflicts:
        raise MappingConflict(
            f"{len(found.conflicts)} of the pairs conflict; nothing was taken in"
        )
    held = _list(tenant.id, installation_id, kind)
    from dotmac_kernel.transactions import conflict_savepoint

    with conflict_savepoint(db):
        for own_id, other_id in found.new:
            _link(db, held, own_id, other_id, by_correction=False)
        record_operation(
            db,
            action="record_link.imported",
            entity_type="record_link",
            tenant_id=held.tenant_id,
            details={
                "actor": str(party.id),
                "connection": str(installation_id),
                "kind": held.kind,
                "taken_in": len(found.new),
                "already_there": len(found.unchanged),
            },
        )
    return found


# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

table_words.say(
    RecordLink,
    written_by=(
        "dotmac_integration.mapping:link",
        "dotmac_integration.mapping:record_removed",
        "dotmac_integration.mapping:correct",
        "dotmac_integration.mapping:import_links",
    ),
    shown=False,
)

__all__ = [
    "CORRECT_PERMISSION",
    "MAPPING_AUDIT_ACTIONS",
    "OWNERS_POINT",
    "MappingOwner",
    "Conflict",
    "ImportPreview",
    "MappingConflict",
    "MappingError",
    "MappingNotPermitted",
    "RecordLink",
    "Takeover",
    "correct",
    "import_links",
    "link",
    "partners",
    "preview_import",
    "record_removed",
    "take_over",
    "takeovers",
    "unmapped",
]
