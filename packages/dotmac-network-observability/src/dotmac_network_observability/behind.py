"""An alarm hangs under another's when its device can only be reached through
that one, and that one is down. What tells people takes only alarms that hang
under none. Where the links don't say, an alarm stays its own."""

from __future__ import annotations

from typing import Any, Final, Protocol
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_network_observability.contracts import AlertState
from dotmac_network_observability.models import AlarmRule, Alert, WatchedDevice

#: Its entry's target is a :class:`Paths`.
PATHS: Final = "network_observability.paths"


class Paths(Protocol):
    def above(self, db: Any, tenant_id: UUID, device_ref: str) -> list[str] | None:
        """The devices ``device_ref`` is fed by, or ``None`` when unsaid."""
        ...


def _root(
    db: Session,
    tenant_id: UUID,
    paths: Paths,
    device_ref: str,
    answers: dict[str, str | None],
    seen: frozenset[str],
) -> str | None:
    """The down device every way to ``device_ref`` goes through, the highest
    one; ``None`` when any way may be open, or the links don't say."""
    fed = paths.above(db, tenant_id, device_ref)
    if not fed:
        return None
    seen = seen | {device_ref}
    roots = []
    for parent in fed:
        if parent in seen or answers.get(parent) == "up":
            return None
        higher = _root(db, tenant_id, paths, parent, answers, seen)
        if answers.get(parent) == "down":
            roots.append(higher or parent)
        elif higher is not None:  # not watched: what is above it decides
            roots.append(higher)
        else:
            return None
    return min(roots)


def hang(db: Session, *, tenant_id: UUID, paths: Paths) -> int:
    """Place every open "does not answer" alarm; the number that hang."""
    answers = {
        row.device_ref: row.reachable
        for row in db.scalars(
            select(WatchedDevice).where(
                WatchedDevice.tenant_id == tenant_id, WatchedDevice.watched.is_(True)
            )
        )
    }
    rules = {
        f"rule:{rule_id}"
        for rule_id in db.scalars(
            select(AlarmRule.id).where(
                AlarmRule.tenant_id == tenant_id, AlarmRule.metric_code == "reachable"
            )
        )
    }
    open_alerts = db.scalars(
        select(Alert)
        .where(Alert.tenant_id == tenant_id, Alert.state == AlertState.OPEN.value)
        .order_by(Alert.opened_at, Alert.id)
    ).all()
    down: dict[str, Alert] = {}
    for alert in open_alerts:
        if alert.rule_ref in rules:
            down.setdefault(alert.subject_ref, alert)
    hanging = 0
    for alert in open_alerts:
        under = None
        if alert.rule_ref in rules and answers.get(alert.subject_ref) == "down":
            root = _root(db, tenant_id, paths, alert.subject_ref, answers, frozenset())
            if root is not None and root in down:
                under = down[root].id
        alert.under_id = under
        hanging += under is not None
    db.flush()
    return hanging


__all__ = ["PATHS", "Paths", "hang"]
