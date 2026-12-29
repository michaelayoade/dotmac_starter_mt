"""Who is asking, and whether they may. Every entry point goes through here.

The decision is the Kernel's (`authorize_party`); this module only says which
rights and which run. `people` answers "who is this person now?" from the
application's own records, so a worker sees a right that has been taken away.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from dotmac_kernel.models import Tenant
from dotmac_kernel.signed_in import SignedInPerson
from sqlalchemy.orm import Session

from dotmac_imports.contracts import ImportRefused, ImportRunNotFound
from dotmac_imports.kinds import ImportKind
from dotmac_imports.models import ImportRun

#: Open another person's run.
SEE_ALL_PERMISSION: Final = "imports.runs.see_all"

PeopleResolver = Callable[[Session, UUID, UUID], "SignedInPerson | None"]


@dataclass(frozen=True, slots=True)
class ImportCaller:
    """The tenant and person an operation is done for, in requests and workers."""

    tenant_id: UUID
    person_id: UUID
    people: PeopleResolver


def require_rights(
    db: Session,
    caller: ImportCaller,
    codes: Iterable[str],
    *,
    person_id: UUID | None = None,
    changing: bool = True,
    audience: str | None = None,
) -> None:
    """Refuse unless the person holds every code now and, where an audience is
    said, asks as that audience."""
    from dotmac_kernel.deps import authorize_party

    person = _person(db, caller, person_id or caller.person_id, changing)
    if audience is not None and audience_of(person) != audience:
        raise ImportRefused("person_refused", "this person may not use imports here")
    tenant = Tenant(id=caller.tenant_id)
    for code in codes:
        if not authorize_party(db, tenant=tenant, party=person, code=code):
            raise ImportRefused("right_missing", f"the right {code} is needed")


def audience_of(person: object) -> str:
    """As whom the person asks. Who names no audience is refused: a bare party
    record may as well be a customer or a partner, so it never counts as staff."""
    if not isinstance(person, SignedInPerson) or not person.audience:
        raise ImportRefused("person_refused", "this person may not use imports here")
    return person.audience


def caller_audience(db: Session, caller: ImportCaller) -> str:
    return audience_of(_person(db, caller, caller.person_id, False))


def held_rights(
    db: Session, caller: ImportCaller, codes: Iterable[str]
) -> frozenset[str]:
    """Which of these rights the caller holds now, to look. Reads the person once
    and asks each right once; a person who may not use imports is refused."""
    return held_and_audience(db, caller, codes)[0]


def held_and_audience(
    db: Session, caller: ImportCaller, codes: Iterable[str]
) -> tuple[frozenset[str], str]:
    """``held_rights`` and as whom the caller asks, from one look at the person."""
    from dotmac_kernel.deps import authorize_party

    person = _person(db, caller, caller.person_id, False)
    tenant = Tenant(id=caller.tenant_id)
    held = frozenset(
        code
        for code in set(codes)
        if authorize_party(db, tenant=tenant, party=person, code=code)
    )
    return held, audience_of(person)


def _person(
    db: Session, caller: ImportCaller, wanted: UUID, changing: bool
) -> SignedInPerson:
    person = caller.people(db, caller.tenant_id, wanted)
    if (
        person is None
        or person.id != wanted
        or person.tenant_id != caller.tenant_id
        or (changing and isinstance(person, SignedInPerson) and person.read_only)
    ):
        raise ImportRefused("person_refused", "this person may not use imports here")
    return person


def is_read_only(db: Session, caller: ImportCaller) -> bool:
    """Whether the caller is here to look only."""
    person = caller.people(db, caller.tenant_id, caller.person_id)
    return isinstance(person, SignedInPerson) and person.read_only


def kind_rights(kind: ImportKind, fields: Iterable[str]) -> tuple[str, ...]:
    """The kind's right, then the stricter right of any field being written."""
    written = set(fields)
    return (
        kind.permission,
        *kind.also,
        *sorted(
            {
                field.write_permission
                for field in kind.fields.fields
                if field.write_permission and field.name in written
            }
        ),
    )


def starter_of(run: ImportRun) -> UUID | None:
    try:
        return UUID(str(run.created_by))
    except ValueError:
        return None


def require_run(
    db: Session,
    caller: ImportCaller,
    run: ImportRun,
    kind: ImportKind,
    *,
    changing: bool = True,
) -> None:
    """Tenant, kind right, field rights and ownership of one run."""
    if run.tenant_id != caller.tenant_id:
        raise ImportRunNotFound(f"no import run {run.id} in this tenant")
    fields = (str(pair[0]) for pair in (run.column_mapping or []))
    require_rights(
        db,
        caller,
        kind_rights(kind, fields),
        changing=changing,
        audience=run.audience,
    )
    if starter_of(run) != caller.person_id:
        require_rights(db, caller, (SEE_ALL_PERMISSION,), changing=changing)


__all__ = [
    "SEE_ALL_PERMISSION",
    "ImportCaller",
    "PeopleResolver",
    "audience_of",
    "caller_audience",
    "held_rights",
    "kind_rights",
    "require_rights",
    "require_run",
    "starter_of",
]
