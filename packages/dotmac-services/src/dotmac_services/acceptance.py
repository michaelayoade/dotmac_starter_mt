"""Customer care accepts a new service. It holds nothing up: the service, its
charges and its messages don't look at it.

A started service waits only while the setting is on. What stands so now is
read from whoever owns it, shown beside the press, and refuses nothing:
a contributor to ``services.before_acceptance`` gives
``lines(db, tenant_id, service_id, refs) -> [(label, what is so)]``."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve_value,
)
from sqlalchemy.orm import Session

from dotmac_services.contracts import Acceptance, Conflict
from dotmac_services.models import ServiceInstance

BEFORE_ACCEPTANCE_POINT: Final = "services.before_acceptance"

NEW_SERVICES_WAIT: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("services"),
    key="acceptance.new_services_wait",
    value_type=SettingValueType("boolean"),
    default=False,
    label="New services wait for customer care",
    description=(
        "A service that starts waits to be accepted. Nothing is held up: the "
        "service, its charges and its messages go on."
    ),
)
register_specs([NEW_SERVICES_WAIT])


def began(db: Session, row: ServiceInstance, now: datetime) -> None:
    """The service has just started here."""
    if resolve_value(
        db,
        NEW_SERVICES_WAIT.domain,
        NEW_SERVICES_WAIT.key,
        tenant_id=row.tenant_id,
    ):
        row.acceptance = Acceptance.WAITING
        row.acceptance_at = now


def ended(row: ServiceInstance) -> None:
    """An ended service waits for nobody."""
    if row.acceptance in (Acceptance.WAITING, Acceptance.NEEDS_ATTENTION):
        row.acceptance = None


def say(
    row: ServiceInstance,
    *,
    was: Acceptance,
    now_is: Acceptance,
    by: str,
    words: str,
    now: datetime,
    needs_words: bool,
) -> None:
    """One step, on the locked service."""
    if row.acceptance != was:
        raise Conflict(f"the service does not stand at {was.value}")
    words = words.strip()
    if needs_words and not words:
        raise Conflict("say why")
    row.acceptance = now_is
    row.acceptance_at = now
    row.acceptance_by = by[:160]
    row.acceptance_words = words[:500] or None


def so_now(db: Session, row: ServiceInstance) -> Sequence[tuple[str, str]]:
    """What each contributor says of this service now."""
    try:
        found: Any = active_contributions(BEFORE_ACCEPTANCE_POINT)
    except ContributionError:
        return []
    refs = tuple(str(ref) for ref in (row.id, row.subscription_id) if ref)
    return [
        line
        for entry in found
        for line in entry.target.lines(db, row.tenant_id, row.id, refs)
    ]


def said(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """On the page of a service that waits: what is so now, in one line."""
    found: dict[UUID, str] = {}
    for service_id in ids:
        row = db.get(ServiceInstance, service_id)
        if (
            row is None
            or row.tenant_id != scope.tenant_id
            or row.acceptance not in (Acceptance.WAITING, Acceptance.NEEDS_ATTENTION)
        ):
            continue
        found[row.id] = "; ".join(f"{label}: {what}" for label, what in so_now(db, row))
    return found
