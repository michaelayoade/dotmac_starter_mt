"""Settings snapshot, assembly-bound ports and the runtime bundle of the intake.

Accounting imports no producer (ADR-0006 s2). Everything a producer or the
deployment supplies arrives through a Protocol the assembly binds:

* :class:`ProjectionFloorPort` lists the producer's facts that have no
  consequence (the enable guard);
* :class:`ProducerSummaryPort` lets the rescan job pull a UTC-day summary (T1);
  across deployments (T2) the same summaries are pushed to
  ``reconcile_window``;
* :class:`PostingHealthSink` raises health observations.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any, Protocol, runtime_checkable
from uuid import UUID
from zoneinfo import ZoneInfo

from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve_strict
from sqlalchemy.orm import Session

from dotmac_accounting.contracts import PostingConfigRefused
from dotmac_accounting.posting_catalogue import RoleCatalogueRegistry
from dotmac_accounting.posting_contract import OpeningSealSummary, WindowSummary
from dotmac_accounting.posting_health import PostingHealthSink
from dotmac_accounting.posting_settings import (
    CLOSED_PERIOD_POLICY,
    FUNCTIONAL_CURRENCY,
    HISTORY_FLOOR,
    JOURNAL_NUMBER_PREFIX,
    OPENING_ITEMS,
    OUTPUT_TAX_TIMING,
    POSTING_TIMEZONE,
    RESCAN_BATCH,
    RESCAN_DAYS,
    RESUMMARIZE_DAYS,
    SETTLE_SECONDS,
    enabled_spec,
    normalise_rules,
    parse_timing_rows,
    rules_spec,
)


@dataclass(frozen=True, slots=True)
class UnprojectedFact:
    """A producer fact that has no consequence (it predates the producer's
    projection). ``covered_by_seal`` is true when the signed opening trial
    balance already holds it."""

    document_kind: str
    document_id: str
    version: str
    fingerprint: str
    covered_by_seal: bool = False


@runtime_checkable
class ProjectionFloorPort(Protocol):
    def unprojected_facts(
        self, db: Session, scope: Any, owner: str
    ) -> Sequence[UnprojectedFact]: ...


@runtime_checkable
class ProducerSummaryPort(Protocol):
    """T1 pull of a producer's UTC-day summary; ``None`` when unavailable."""

    def summarize_window(
        self, db: Session, scope: Any, owner: str, day: date
    ) -> WindowSummary | None: ...


@runtime_checkable
class OpeningSealSource(Protocol):
    """Pull of the producer's opening-seal statement (R1b section 12).

    Billing owns the content; the composition binds this port. Returns ``None``
    while the window is unsealed. The intake consumes the summary and never
    computes it: accounting reconciles it against its own ``pre_seal`` rows.
    """

    def opening_seal(
        self, db: Session, scope: Any, *, owner: str, window_ref: str
    ) -> OpeningSealSummary | None: ...


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class PostingRuntime:
    """What the engine needs from the assembly."""

    catalogues: RoleCatalogueRegistry
    health: PostingHealthSink | None = None
    clock: Callable[[], datetime] = _utc_now
    projection: ProjectionFloorPort | None = None
    summaries: Mapping[str, ProducerSummaryPort] = field(default_factory=dict)
    seal_sources: Mapping[str, OpeningSealSource] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PostingSettings:
    timezone: ZoneInfo
    policy: str
    timing_rows: list[tuple[date, str]]
    opening_items: str
    functional_currency: str
    settle_seconds: int
    resummarize_days: int
    rescan_days: int
    rescan_batch: int
    history_floor: date
    journal_prefix: str


def _read(db: Session, spec: Any, tenant_id: UUID) -> Any:
    return resolve_strict(db, spec, scope=SettingScope.tenant(tenant_id))


def effective_timezone(db: Session, tenant_id: UUID) -> ZoneInfo:
    """``posting_timezone``, else the tenant display timezone. Raises
    ``posting_timezone_unset`` when neither resolves."""
    configured = str(_read(db, POSTING_TIMEZONE, tenant_id))
    if configured:
        return ZoneInfo(configured)
    try:
        from dotmac_kernel.settings_models import SettingDomain
        from dotmac_kernel.settings_resolver import resolve_value

        name = resolve_value(db, SettingDomain.display, "timezone", tenant_id=tenant_id)
        return ZoneInfo(str(name))
    except Exception as exc:
        raise PostingConfigRefused("posting_timezone_unset") from exc


def load_settings(db: Session, tenant_id: UUID) -> PostingSettings:
    return PostingSettings(
        timezone=effective_timezone(db, tenant_id),
        policy=str(_read(db, CLOSED_PERIOD_POLICY, tenant_id)),
        timing_rows=parse_timing_rows(_read(db, OUTPUT_TAX_TIMING, tenant_id)),
        opening_items=str(_read(db, OPENING_ITEMS, tenant_id)),
        functional_currency=str(_read(db, FUNCTIONAL_CURRENCY, tenant_id)),
        settle_seconds=int(_read(db, SETTLE_SECONDS, tenant_id)),
        resummarize_days=int(_read(db, RESUMMARIZE_DAYS, tenant_id)),
        rescan_days=int(_read(db, RESCAN_DAYS, tenant_id)),
        rescan_batch=int(_read(db, RESCAN_BATCH, tenant_id)),
        history_floor=date.fromisoformat(str(_read(db, HISTORY_FLOOR, tenant_id))),
        journal_prefix=str(_read(db, JOURNAL_NUMBER_PREFIX, tenant_id)),
    )


def read_rules(db: Session, tenant_id: UUID, owner: str) -> dict[str, Any]:
    return normalise_rules(_read(db, rules_spec(owner), tenant_id))


def is_enabled(db: Session, tenant_id: UUID, owner: str) -> bool:
    return bool(_read(db, enabled_spec(owner), tenant_id))


__all__ = [
    "OpeningSealSource",
    "PostingRuntime",
    "PostingSettings",
    "ProducerSummaryPort",
    "ProjectionFloorPort",
    "UnprojectedFact",
    "effective_timezone",
    "is_enabled",
    "load_settings",
    "read_rules",
]
