"""App health: accounting reports that belong to no session (D-1616).

What they say was used is counted nowhere. The line says how many reports came
in the last days over each sign-in connection and leads to them; it adds no
amounts, since the reports of one session carry running totals."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Final

from dotmac_kernel.app_health import (
    NOT_WORKING,
    HealthContext,
    HealthLine,
    HealthSection,
    aware,
)
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select

from dotmac_network_access import settings
from dotmac_network_access.models import (
    AccessCounting,
    AccessSession,
    AccountingObservation,
)
from dotmac_network_access.pages import COUNTING, UNMATCHED_REPORT
from dotmac_network_access.service import of_no_session


def _lines(context: HealthContext) -> list[HealthLine]:
    days = settings.unmatched_report_days(context.db, context.tenant_id)
    # by the sign-in server's own moment of each report
    since = datetime.now(UTC) - timedelta(days=days)
    rows = context.db.execute(
        select(
            AccountingObservation.connection_ref,
            func.count(),
            func.min(AccountingObservation.observed_at),
        )
        .where(
            AccountingObservation.tenant_id == context.tenant_id,
            AccountingObservation.observed_at >= since,
            *of_no_session(),
        )
        .group_by(AccountingObservation.connection_ref)
        .order_by(AccountingObservation.connection_ref)
    ).all()
    return [
        HealthLine(
            f"Sign-in connection {connection[:8]}",
            f"{count} reports in {days} days",
            NOT_WORKING,
            since=aware(first),
        )
        for connection, count, first in rows
    ]


def _silent_counting(context: HealthContext) -> list[HealthLine]:
    """The connection that counts an access server is silent about it while
    another reports it: nothing moves by itself, a person decides."""
    heard: dict[str, dict[str, datetime]] = {}
    for nas_ref, connection, newest in context.db.execute(
        select(
            AccessSession.nas_ref,
            AccessSession.connection_ref,
            func.max(AccessSession.last_seen_at),
        )
        .where(
            AccessSession.tenant_id == context.tenant_id,
            AccessSession.connection_ref.is_not(None),
        )
        .group_by(AccessSession.nas_ref, AccessSession.connection_ref)
    ):
        heard.setdefault(nas_ref, {})[connection] = aware(newest)
    lines = []
    for row in context.db.scalars(
        select(AccessCounting)
        .where(
            AccessCounting.tenant_id == context.tenant_id,
            AccessCounting.until_at.is_(None),
        )
        .order_by(AccessCounting.connection_ref, AccessCounting.nas_ref)
    ):
        said = heard.get(row.nas_ref, {})
        own = said.get(row.connection_ref)
        if context.fresh(own):
            continue
        if any(context.fresh(at) for at in said.values()):
            lines.append(
                HealthLine(
                    f"Sign-in connection {row.connection_ref[:8]}",
                    "counts an access server it is silent about; another reports it",
                    NOT_WORKING,
                    since=own,
                )
            )
    return lines


COUNTING_HEALTH: Final = HealthSection(
    "network_access.counting_connections",
    LocalizedText("network_access.health.counting", "Counting connections"),
    _silent_counting,
    order=71,
    page=f"staff:{COUNTING.kind.declared.spec.route}",
)

UNMATCHED_HEALTH: Final = HealthSection(
    "network_access.reports_of_no_session",
    LocalizedText("network_access.health.unmatched", "Reports of no session"),
    _lines,
    order=70,
    page=f"staff:{UNMATCHED_REPORT.kind.declared.spec.route}",
)
