"""Records only `sees_all` showed are written down.

A data object may say ``sees_all_recorded``, an audit action. A staff read that
returns a record the person's ``own`` condition would not have given is written
with who, when and the ids, never the content, in a transaction of its own and
before the rows are handed over. If it cannot be written, the read is refused.
A row seen through such a record is written under the parent's action. Roads that
show a record without reading rows use ``dataset_query.record_shown``.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID

from dotmac_kernel.audit import write_audit_event

#: Ids in one line of history; a large file takes several lines.
_PORTION = 1000

#: ``(tenant, person, data code, action)`` to the ids, while a file is made.
_Seen = dict[tuple[UUID, UUID, str, str], set[str]]
_GATHERING: ContextVar[_Seen | None] = ContextVar("private_reads", default=None)


def seen(
    tenant_id: UUID, person_id: UUID, code: str, action: str, ids: Sequence[str]
) -> None:
    key = (tenant_id, person_id, code, action)
    held = _GATHERING.get()
    if held is None:
        _write(key, ids)
    else:
        held.setdefault(key, set()).update(ids)


def totals(
    tenant_id: UUID, person_id: UUID, code: str, action: str, filters: Sequence[str]
) -> None:
    """Totals of data holding such records were asked for: the filters' names."""
    key = (tenant_id, person_id, code, action)
    _write(key, (), filters)


@contextmanager
def gathered() -> Iterator[None]:
    """One record for a whole export instead of one for each batch. Written as
    the block ends, so put it around the reading and before the file is given
    out."""
    if _GATHERING.get() is not None:
        yield
        return
    held: _Seen = {}
    token = _GATHERING.set(held)
    try:
        yield
    finally:
        _GATHERING.reset(token)
        for key, ids in held.items():
            _write(key, sorted(ids))


def _write(
    key: tuple[UUID, UUID, str, str],
    ids: Sequence[str],
    totals_by: Sequence[str] | None = None,
) -> None:
    from dotmac_kernel.session_runtime import resolve_database_runtime

    tenant_id, person_id, code, action = key
    said: list[dict[str, object]]
    if totals_by is not None:
        said = [{"totals": True, "filters": list(totals_by)}]
    else:
        said = [
            {"ids": list(ids[at : at + _PORTION])}
            for at in range(0, len(ids), _PORTION)
        ]
    # One transaction: all of the portions are written, or the read is refused.
    with resolve_database_runtime().recording_session(tenant_id) as db:
        for details in said:
            write_audit_event(
                db,
                tenant_id=tenant_id,
                actor_type="user",
                actor_id=str(person_id),
                action=action,
                entity_type=code,
                details=details,
            )
