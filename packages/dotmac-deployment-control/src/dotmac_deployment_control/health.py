"""Customers' installations on the operator's health page. Counts only: no
server, customer or app is named, and nothing an app holds is read."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from dotmac_kernel.app_health import (
    DEPLOYMENT,
    NOT_WORKING,
    UNKNOWN,
    WORKING,
    HealthContext,
    HealthLine,
    HealthSection,
    aware,
)
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_deployment_control import facts, service, settings

SERVERS_TITLE = LocalizedText("deployment_control.health.servers", "Servers")
ORDERS_TITLE = LocalizedText("deployment_control.health.orders", "Installations")
SIGNER_TITLE = LocalizedText("deployment_control.health.signer", "Order signer")
SIGNED_TITLE = LocalizedText("deployment_control.health.signed", "Signed today")


def _counted(name: str, number: int) -> HealthLine:
    return HealthLine(name, str(number), NOT_WORKING if number else WORKING)


def _servers(context: HealthContext) -> list[HealthLine]:
    active = [s for s in service.list_servers(context.db) if s.status == "active"]
    if not active:
        return [HealthLine("servers", "none yet", UNKNOWN)]
    minutes = resolve(context.db, settings.SILENT_MINUTES, tenant_id=None)
    free = resolve(context.db, settings.DISK_WARN_GB, tenant_id=None) * 1024**3
    before = datetime.now(UTC) - timedelta(minutes=minutes)
    silent = sum(
        s.last_contact_at is None or aware(s.last_contact_at) < before for s in active
    )
    full = sum(
        s.free_disk_bytes is not None and s.free_disk_bytes < free for s in active
    )
    hours = resolve(context.db, settings.BACKUP_HOURS, tenant_id=None)
    old = (datetime.now(UTC) - timedelta(hours=hours)).timestamp()
    by_id = {s.id: s for s in active}
    missing = unwell = 0
    targets = service.list_targets(context.db, facts.TargetFilter(page_size=200))
    for target in targets.targets:
        server = by_id.get(target.server_id) if target.server_id else None
        if server is None or target.status == "decommissioned":
            continue
        night = (server.backup_state or {}).get(target.target_ref)
        if night is None or night["checked_at"] < old:
            missing += 1
        elif any(night["datasets"].values()) or not night["datasets"]:
            unwell += 1
    return [
        _counted("silent", silent),
        _counted("low on disk", full),
        _counted("backup not reported", missing),
        _counted("backup not well", unwell),
    ]


def _orders(context: HealthContext) -> list[HealthLine]:
    failed = waiting = unconfirmed = unsigned = 0
    late = datetime.now(UTC) - timedelta(minutes=5)
    targets = service.list_targets(context.db, facts.TargetFilter(page_size=200))
    for target in targets.targets:
        if target.status == "decommissioned":
            continue
        history = service.history(context.db, target.id, limit=20)
        newest = next((r for r in history if r.operation != "report"), None)
        if newest is None:
            continue
        waiting += newest.status == "needs_choice"
        failed += newest.status in ("failed_unchanged", "went_back", "refused")
        unconfirmed += bool(newest.confirm_by and not newest.confirmed_at)
        unsigned += bool(
            newest.status == "ordered"
            and newest.signed_at is None
            and newest.ordered_at
            and aware(newest.ordered_at) < late
        )
    return [
        _counted("waiting for a choice", waiting),
        _counted("last order failed", failed),
        _counted("not confirmed", unconfirmed),
        _counted("not signed", unsigned),
    ]


def _signer(context: HealthContext) -> list[HealthLine]:
    seen = resolve(context.db, settings.SIGNER_SEEN, tenant_id=None)
    if not seen:
        return [HealthLine("signer", "not seen yet", UNKNOWN)]
    at = datetime.fromisoformat(seen)
    minutes = resolve(context.db, settings.SIGNER_SILENT_MINUTES, tenant_id=None)
    silent = datetime.now(UTC) - at > timedelta(minutes=minutes)
    return [
        HealthLine(
            "signer",
            "silent" if silent else "",
            NOT_WORKING if silent else WORKING,
            since=at,
        )
    ]


def _signed(context: HealthContext) -> list[HealthLine]:
    """Who asked, who approved and what changes, for the last day: an approval
    nobody made is seen here and in the notice."""
    since = datetime.now(UTC) - timedelta(days=1)
    return [
        HealthLine(f"order {s.order_number}", "; ".join(s.text().splitlines()), WORKING)
        for s in service.signed_summaries(context.db, since)
    ]


SECTIONS = (
    HealthSection(
        "deployment_control.servers",
        SERVERS_TITLE,
        _servers,
        scope=DEPLOYMENT,
        order=60,
        alarm="now",
    ),
    HealthSection(
        "deployment_control.orders",
        ORDERS_TITLE,
        _orders,
        scope=DEPLOYMENT,
        order=61,
        alarm="workday",
    ),
    HealthSection(
        "deployment_control.signer",
        SIGNER_TITLE,
        _signer,
        scope=DEPLOYMENT,
        order=13,
        alarm="now",
    ),
    HealthSection(
        "deployment_control.signed",
        SIGNED_TITLE,
        _signed,
        scope=DEPLOYMENT,
        order=62,
    ),
)

__all__ = ["ORDERS_TITLE", "SECTIONS", "SERVERS_TITLE", "SIGNED_TITLE", "SIGNER_TITLE"]
