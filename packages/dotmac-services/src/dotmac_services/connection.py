"""Check my connection: what is already recorded about one service. Nothing is
asked of equipment and nothing is sent.

Modules that know more give to ``services.connection_facts``:
``facts(db, tenant_id, *, service_id, refs, own_refs, now, quiet_minutes)``
answering
``[{"code", "state", "words", "at"}]``. ``words`` are for staff; a customer is
told from ``code`` and ``state`` alone, so no device, address or other customer
can reach them. ``refs`` is where the service is, shared equipment included;
``own_refs`` is what hangs on this one service and may speak as theirs."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.datasets import STAFF
from dotmac_kernel.display import settings_display
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve_value,
)
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_services.contracts import CauseKind, ServiceStatus
from dotmac_services.models import ServiceInstance, ServiceOutage
from dotmac_services.offline import QUIET_MINUTES
from dotmac_services.rules import OVERRIDABLE
from dotmac_services.running import standing_causes

CONNECTION_POINT: Final = "services.connection_facts"
#: Whose words may name an outage or planned work.
_OUTAGES: Final = "services.service_outage.read"

SHOW_CUSTOMER: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("services"),
    key="connection.show_customer",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Customers may check their own connection",
    description="They are told in plain words what is on record; nothing is sent.",
)
register_specs([SHOW_CUSTOMER])

_CUSTOMER_SAYS: Final = {
    ("account", "bad"): "Your service is off because your account is not in order.",
    ("data", "bad"): "Your data limit is reached.",
    ("service", "bad"): "Your service is not switched on.",
    ("service", "new"): "Your service hasn't started yet.",
    ("outage", "bad"): "A fault is known where you are.",
    ("maintenance", "bad"): "Planned work is going on where you are.",
    ("session", "good"): "Your connection is on.",
    ("session", "bad"): "Your connection is off.",
    ("session", "unknown"): "We haven't heard from your connection lately.",
    ("signal", "good"): "The line signal is seen.",
    ("signal", "bad"): "No line signal is seen.",
    ("signal", "unknown"): "The line signal has not been read lately.",
    ("device", "good"): "The equipment answers.",
    ("device", "bad"): "The equipment does not answer.",
}
#: What says something about the line itself.
_LINE: Final = frozenset({"session", "signal", "device"})
_NO_READING: Final = "There is no reading of your connection on record."
#: Said with its moment.
_TIMED: Final = frozenset({"session", "signal"})


def _partners() -> list[Callable[..., Any]]:
    try:
        found: Any = active_contributions(CONNECTION_POINT)
    except ContributionError:
        return []
    return [entry.target for entry in found]


def _own_refs(db: Session, tenant_id: UUID, row: ServiceInstance) -> list[str]:
    """The service's own device, and only while no other service uses it:
    shared equipment never answers as the customer's."""
    ref = row.device_ref
    if not ref:
        return []
    shared = db.scalar(
        select(ServiceInstance.id)
        .where(
            ServiceInstance.tenant_id == tenant_id,
            ServiceInstance.id != row.id,
            ServiceInstance.status != ServiceStatus.TERMINATED,
            or_(
                ServiceInstance.device_ref == ref,
                ServiceInstance.served_from_ref == ref,
            ),
        )
        .limit(1)
    )
    return [] if shared is not None else [ref]


def facts(
    db: Session, tenant_id: UUID, row: ServiceInstance, now: datetime
) -> list[dict[str, Any]]:
    """Every line on record for one service, services' own first."""
    found: list[dict[str, Any]] = []
    # said only when it is why the service is off: that a bill is not overdue
    # is not known here, so nothing is ever called "in order"
    # a service that never ran is off for nothing the customer did
    if row.status == ServiceStatus.SUSPENDED:
        kinds = {c.kind for c in standing_causes(db, row)}
        until = row.override_until
        if until is not None and until.replace(tzinfo=until.tzinfo or UTC) > now:
            kinds -= OVERRIDABLE  # kept on over these: they are not why
        for kind, code, words in (
            (CauseKind.NOT_PAID, "account", "Off: account not in order"),
            (CauseKind.LIMIT, "data", "Data limit reached"),
        ):
            if kind in kinds:
                found.append({"code": code, "state": "bad", "words": words, "at": None})
    if row.status != ServiceStatus.ACTIVE:
        found.append(
            {
                "code": "service",
                "state": "new" if row.status == ServiceStatus.ORDERED else "bad",
                "words": row.why_off or row.status.value.capitalize(),
                "at": row.off_since,
            }
        )
    outage = db.scalar(
        select(ServiceOutage)
        .where(
            ServiceOutage.tenant_id == tenant_id,
            ServiceOutage.service_id == row.id,
            ServiceOutage.ended_at.is_(None),
        )
        .order_by(ServiceOutage.started_at)
        .limit(1)
    )
    if outage is not None:
        found.append(
            {
                "code": "outage",
                "state": "bad",
                "words": outage.summary,
                "at": outage.started_at,
            }
        )
    refs = [ref for ref in (row.device_ref, row.served_from_ref) if ref]
    quiet = int(
        resolve_value(db, QUIET_MINUTES.domain, QUIET_MINUTES.key, tenant_id=tenant_id)
    )
    own = _own_refs(db, tenant_id, row)
    for partner in _partners():
        found += partner(
            db,
            tenant_id,
            service_id=row.id,
            refs=refs,
            own_refs=own,
            now=now,
            quiet_minutes=quiet,
        )
    return found


def _when(at: datetime | None, zone: Any) -> str:
    if at is None:
        return ""
    at = at if at.tzinfo else at.replace(tzinfo=UTC)
    return f"{at.astimezone(zone):%Y-%m-%d %H:%M}"


def lines(
    db: Session,
    tenant_id: UUID,
    row: ServiceInstance,
    *,
    staff: bool,
    holds: Callable[[str], bool],
) -> list[tuple[str, str]]:
    """``(code, sentence)`` for the one asking."""
    zone = settings_display(db, tenant_id).timezone
    said: list[tuple[str, str]] = []
    found = facts(db, tenant_id, row, datetime.now(UTC))
    for fact in found:
        code, state = str(fact["code"]), str(fact["state"])
        plain = _CUSTOMER_SAYS.get((code, state))
        hidden = code in ("outage", "maintenance") and not holds(_OUTAGES)
        text = str(fact["words"]) if staff and not hidden else plain
        if not text:
            continue
        when = _when(fact.get("at"), zone)
        if when and (staff or code in _TIMED):
            text = f"{text.rstrip('.')} ({when})"
        said.append((code, text))
    if not _LINE & {str(fact["code"]) for fact in found}:
        said.append(("line", _NO_READING))
    return said


def said(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """The column: nothing of an ended service, and nothing to a customer while
    the company hasn't switched it on."""
    staff = viewer.audience == STAFF
    spec = SHOW_CUSTOMER
    if not staff and not resolve_value(
        db, spec.domain, spec.key, tenant_id=scope.tenant_id
    ):
        return {}
    rows = db.scalars(
        select(ServiceInstance).where(
            ServiceInstance.tenant_id == scope.tenant_id,
            ServiceInstance.id.in_(ids),
            ServiceInstance.status != ServiceStatus.TERMINATED,
        )
    )
    return {
        row.id: " · ".join(
            text.rstrip(".")
            for _, text in lines(
                db, scope.tenant_id, row, staff=staff, holds=viewer.holds
            )
        )
        for row in rows
    }


__all__ = ["CONNECTION_POINT", "SHOW_CUSTOMER", "facts", "lines", "said"]
