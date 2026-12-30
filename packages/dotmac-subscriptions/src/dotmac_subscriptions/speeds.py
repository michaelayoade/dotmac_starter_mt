"""A plan version's speeds: which plans must say them, and what a service gets."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_subscriptions.charges import _line, add_on_on
from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    PlanFamily,
    SubscriptionContractLine,
    SubscriptionContractVersion,
)
from dotmac_subscriptions.service import _stored_utc
from dotmac_subscriptions.settings import PLAN_SPEED_KINDS


@dataclass(frozen=True, slots=True)
class Speeds:
    """kbit/s. Committed: what a dedicated line is promised at least; empty on
    an ordinary plan."""

    down_kbps: int | None
    up_kbps: int | None
    committed_down_kbps: int | None = None
    committed_up_kbps: int | None = None


def needs_speeds(db: Session, tenant_id: UUID, plan: Offer) -> bool:
    family = None if plan.family_id is None else db.get(PlanFamily, plan.family_id)
    kinds = resolve_value(
        db, PLAN_SPEED_KINDS.domain, PLAN_SPEED_KINDS.key, tenant_id=tenant_id
    )
    return family is not None and family.service_kind in {
        word.strip() for word in str(kinds or "").split(",") if word.strip()
    }


def lacks_speeds(
    db: Session, tenant_id: UUID, plan: Offer, version: OfferVersion
) -> bool:
    """A plan of a listed kind without both speeds takes no new sale."""
    return (version.down_kbps is None or version.up_kbps is None) and needs_speeds(
        db, tenant_id, plan
    )


def _terms_at(
    db: Session, tenant_id: UUID, contract_id: UUID, moment: datetime
) -> UUID | None:
    """The terms that run then. Terms written for a later day wait for it;
    before the first terms begin, those are the ones."""
    versions = db.execute(
        select(SubscriptionContractVersion.id, SubscriptionContractVersion.starts_at)
        .where(
            SubscriptionContractVersion.tenant_id == tenant_id,
            SubscriptionContractVersion.contract_id == contract_id,
            SubscriptionContractVersion.state.in_(("effective", "superseded", "ended")),
        )
        .order_by(SubscriptionContractVersion.version.desc())
    ).all()
    if not versions:
        return None
    # each version starts after the one before it
    for at, (key, starts) in enumerate(versions):
        if _stored_utc(starts) <= moment:
            # replaced within their first second: they never ran (as charged)
            if at and _stored_utc(versions[at - 1][1]) <= _stored_utc(
                starts
            ) + timedelta(seconds=1):
                return versions[at - 1][0]
            return key
    return versions[-1][0]


def _held_plan(
    db: Session,
    tenant_id: UUID,
    version_id: UUID,
    line_key: UUID,
    plan: OfferVersion,
) -> OfferVersion:
    """The plan of the line that holds (`charges.held_instead`)."""
    line = _line(db, tenant_id, version_id, line_key)
    if line is None or line.offer_version_id == plan.id:
        return plan
    return db.get(OfferVersion, line.offer_version_id) or plan


def gives_no_speed(extra: OfferVersion, plan: OfferVersion) -> bool:
    """An extra's speed is a total, not an addition: one that says a speed and
    none above the plan's gives nothing. One that says no speed is something
    else."""
    pairs = [
        (getattr(extra, name), getattr(plan, name))
        for name in (
            "down_kbps",
            "up_kbps",
            "committed_down_kbps",
            "committed_up_kbps",
        )
    ]
    if all(said is None for said, _ in pairs):
        return False
    return all(said is None or (had is not None and said <= had) for said, had in pairs)


def speeds_of(
    db: Session, tenant_id: UUID, contract_id: UUID, at: datetime | None = None
) -> Speeds | None:
    """The speed the service should have ``at`` (else now): the plan of the
    terms running then and every extra
    that is paid or allowed to run, each figure the fastest of them. An extra
    never slows the plan. None: the terms say no speed."""
    moment = at or datetime.now(UTC)
    version_id = _terms_at(db, tenant_id, contract_id, moment)
    if version_id is None:
        return None
    found = db.execute(
        select(
            OfferVersion,
            SubscriptionContractLine.add_on,
            SubscriptionContractLine.contract_line_key,
        )
        .join(
            SubscriptionContractLine,
            SubscriptionContractLine.offer_version_id == OfferVersion.id,
        )
        .where(
            SubscriptionContractLine.tenant_id == tenant_id,
            SubscriptionContractLine.contract_version_id == version_id,
            OfferVersion.down_kbps.is_not(None),
        )
    ).all()
    held = [
        _held_plan(db, tenant_id, version_id, line_key, plan)
        for plan, add_on, line_key in found
        if not add_on or add_on_on(db, tenant_id, contract_id, line_key, moment)
    ]

    def fastest(name: str) -> int | None:
        said = [getattr(plan, name) for plan in held]
        return max((one for one in said if one is not None), default=None)

    if not held:
        return None
    return Speeds(
        fastest("down_kbps"),
        fastest("up_kbps"),
        fastest("committed_down_kbps"),
        fastest("committed_up_kbps"),
    )


__all__ = ["Speeds", "gives_no_speed", "lacks_speeds", "needs_speeds", "speeds_of"]
