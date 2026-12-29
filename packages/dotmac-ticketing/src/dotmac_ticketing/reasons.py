"""Reasons for a status move, as tenant data.

A tenant's rows are authoritative for their own codes (a row can retire a
code-declared reason or add one); a code with no row falls back to the reasons
the modules declared in code (``vocabulary``). Every function runs in the
CALLER's save (flush only, never commit or open a savepoint) and takes ``scope``
as a keyword.
"""

from __future__ import annotations

from uuid import UUID, uuid4

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from dotmac_ticketing.contracts import (
    Holds,
    SaveReason,
    Status,
    TicketActor,
)
from dotmac_ticketing.models import TicketReason
from dotmac_ticketing.rights import require_administer
from dotmac_ticketing.vocabulary import (
    UnknownReasonError,
    registered_reasons,
    validate_reason,
)

_CODE_MAX = 64


def _tenant(scope: TenantScope):
    if not isinstance(scope, TenantScope):
        raise TypeError("dotmac-ticketing requires an explicit TenantScope")
    return scope.tenant_id


def _clean_code(code: str) -> str:
    out = (code or "").strip().lower()
    if not out or len(out) > _CODE_MAX:
        raise BadRequestError(f"a reason code is 1 to {_CODE_MAX} characters")
    return out


def save_reason(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    reason: SaveReason,
    expected_version: int | None = None,
) -> UUID:
    """Add a reason, or change the tenant's row for its code (then
    ``expected_version`` is required). Retire one with ``active=False``."""
    require_administer(actor, holds)
    code = _clean_code(reason.code)
    label = reason.label.strip()
    if not label or len(label) > 120:
        raise BadRequestError("a reason label is 1 to 120 characters")
    statuses = sorted({s.value for s in reason.statuses})
    if not statuses:
        raise BadRequestError("a reason must say at least one status it fits")
    for status in reason.statuses:
        if not isinstance(status, Status) or status is Status.MERGED:
            raise BadRequestError("a reason cannot be tied to that status")
    tenant = _tenant(scope)
    row = db.scalar(
        select(TicketReason).where(
            TicketReason.tenant_id == tenant, TicketReason.code == code
        )
    )
    if row is None:
        row = TicketReason(
            id=uuid4(),
            tenant_id=tenant,
            code=code,
            label=label,
            statuses=statuses,
            position=reason.position,
            active=reason.active,
            version=1,
        )
        db.add(row)
        db.flush()
        return row.id
    if expected_version is None:
        raise BadRequestError(f"reason {code!r} exists; give its version to change it")
    if row.version != expected_version:
        raise ConflictError(f"reason {code!r} changed; reload it")
    if (
        row.label == label
        and row.statuses == statuses
        and row.position == reason.position
        and row.active == reason.active
    ):
        return row.id  # nothing changes: no new version
    result = db.execute(
        update(TicketReason)
        .where(
            TicketReason.tenant_id == tenant,
            TicketReason.id == row.id,
            TicketReason.version == expected_version,
        )
        .values(
            label=label,
            statuses=statuses,
            position=reason.position,
            active=reason.active,
            version=expected_version + 1,
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        raise ConflictError(f"reason {code!r} changed; reload it")
    db.flush()
    return row.id


def _own(db: Session, scope: TenantScope) -> dict[str, TicketReason]:
    rows = db.scalars(
        select(TicketReason).where(TicketReason.tenant_id == _tenant(scope))
    ).all()
    return {r.code: r for r in rows}


def reasons_for(
    db: Session, *, scope: TenantScope, status: Status
) -> tuple[SaveReason, ...]:
    """The reasons a move to ``status`` may carry: the tenant's active rows for
    it, plus the code-declared ones the tenant has not overridden."""
    own = _own(db, scope)
    out: list[SaveReason] = []
    for spec in registered_reasons():
        if spec.code not in own and status in spec.statuses:
            out.append(SaveReason(spec.code, spec.description, tuple(spec.statuses)))
    for row in own.values():
        if row.active and status.value in row.statuses:
            out.append(
                SaveReason(
                    row.code,
                    row.label,
                    tuple(Status(s) for s in row.statuses),
                    row.position,
                    True,
                )
            )
    return tuple(sorted(out, key=lambda r: (r.position, r.code)))


def known_reason_codes(db: Session, *, scope: TenantScope) -> set[str]:
    """Every reason code the tenant can see: declared in code or its own rows."""
    return {s.code for s in registered_reasons()} | set(_own(db, scope))


def reason_labels(db: Session, *, scope: TenantScope) -> dict[str, str]:
    """A short label per reason code, for screens. The tenant's own wording wins,
    then the label of the tenant's own row, then the one the declaring module
    gave, then one made from the code (``awaiting_parts`` -> ``Awaiting parts``)."""
    from dotmac_ticketing.settings import read_settings

    out: dict[str, str] = {}
    for spec in registered_reasons():
        out[spec.code] = spec.label or spec.code.replace("_", " ").capitalize()
    for code, row in _own(db, scope).items():
        out[code] = row.label
    out.update(dict(read_settings(db, scope=scope).reason_labels))
    return out


def resolve_reason(
    db: Session, scope: TenantScope, reason: str | None, status: Status
) -> str | None:
    """The canonical reason for a move to ``status``, or ``UnknownReasonError``.
    A tenant row decides for its own code; otherwise the code-declared one."""
    if reason is None:
        return None
    code = reason.strip().lower()
    if not code:
        return None
    row = _own(db, scope).get(code)
    if row is None:
        return validate_reason(reason, status)
    if not row.active or status.value not in row.statuses:
        raise UnknownReasonError(f"reason {code!r} is not available for {status.value}")
    return code
