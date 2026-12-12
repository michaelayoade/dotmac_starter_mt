"""Settings snapshot, assembly-bound ports and the runtime bundle of the intake.

Accounting imports no producer (ADR-0006 s2). Everything a producer or the
deployment supplies arrives through a Protocol the assembly binds:

* :class:`ProjectionFloorPort` lists the producer's facts that have no
  consequence (the enable guard);
* :class:`WindowSummarySource` (per owner) lets the rescan job pull a UTC-day
  summary (T1); across deployments (T2) the same summaries are pushed to
  ``reconcile_window``;
* ``OpeningSealSource`` (A1, per owner) lets the retry job pull the opening seal
  statement; ``record_opening_seal`` is the push;
* :class:`PostingHealthSink` raises health observations.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any, Protocol, runtime_checkable
from uuid import UUID
from zoneinfo import ZoneInfo

from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve_strict
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_accounting.contracts import PostingConfigRefused
from dotmac_accounting.posting_catalogue import RoleCatalogueRegistry
from dotmac_accounting.posting_contract import (
    OpeningSealSource,
    OpeningSealSummary,
    WindowSummary,
)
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
class WindowSummaryLike(Protocol):
    """What the intake needs from a producer's UTC-day summary; the producer's
    own frozen value with these attributes satisfies it (no mapping code). The
    intake validates every value it reads (``coerce_window_summary``)."""

    @property
    def window_date(self) -> date: ...

    @property
    def count(self) -> int: ...

    @property
    def chained_digest(self) -> str: ...


@runtime_checkable
class WindowSummarySource(Protocol):
    """Per-owner read port the composition registers (the producer's own
    window summary function).

    Contract (R2 F8): for EVERY settled UTC day at or after ``history_floor`` the
    producer returns a summary, ``(0, CHAIN_SEED)`` when it has no consequences
    that day (pre-projection days have none). It returns ``None`` only for a day
    it has not settled yet. A permanently ``None`` day would hold a close open."""

    def __call__(
        self, db: Session, scope: Any, *, window_date: date
    ) -> WindowSummaryLike | None: ...


class SummaryInvalid(ValueError):
    """A summary read through a port failed validation (code only, no value)."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def coerce_window_summary(
    value: Any, *, expected_day: date | None = None
) -> WindowSummary:
    """Validate and copy a structural window summary; never trusts the shape."""
    try:
        day, count, digest = value.window_date, value.count, value.chained_digest
    except AttributeError:
        raise SummaryInvalid("window_summary_shape") from None
    if (
        not isinstance(day, date)
        or isinstance(day, datetime)
        or not _is_count(count)
        or not isinstance(digest, str)
        or _HEX64.fullmatch(digest) is None
    ):
        raise SummaryInvalid("window_summary_invalid")
    if expected_day is not None and day != expected_day:
        raise SummaryInvalid("window_summary_wrong_day")
    return WindowSummary(day, count, digest)


def coerce_seal_summary(
    value: Any, *, expected_ref: str | None = None
) -> OpeningSealSummary:
    """Validate and copy a structural seal summary (field types, an aware
    ``sealed_at``, 64-hex digest, ascending unique held keys)."""
    try:
        ref = value.window_ref
        sealed = value.sealed_at
        count = value.pre_seal_count
        digest = value.chained_digest
        keys = value.held_partition_keys
    except AttributeError:
        raise SummaryInvalid("seal_summary_shape") from None
    if (
        not isinstance(ref, str)
        or not ref
        or not isinstance(sealed, datetime)
        or sealed.tzinfo is None
        or sealed.utcoffset() is None
        or not _is_count(count)
        or not isinstance(digest, str)
        or _HEX64.fullmatch(digest) is None
        or not isinstance(keys, tuple | list)
        or not all(isinstance(k, str) and k for k in keys)
    ):
        raise SummaryInvalid("seal_summary_invalid")
    if list(keys) != sorted(set(keys)):
        raise SummaryInvalid("seal_summary_held_keys")
    if expected_ref is not None and ref != expected_ref:
        raise SummaryInvalid("seal_summary_wrong_window")
    return OpeningSealSummary(ref, sealed, count, digest, tuple(keys))


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class PostingRuntime:
    """What the engine needs from the assembly."""

    catalogues: RoleCatalogueRegistry
    health: PostingHealthSink
    clock: Callable[[], datetime] = _utc_now
    projection: ProjectionFloorPort | None = None
    window_sources: Mapping[str, WindowSummarySource] = field(default_factory=dict)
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
    """The STORED ``posting_timezone``. There is no fallback: a ledger date must
    not follow a UI preference that can change at any time (R2 F4). Enabling an
    owner writes the resolved zone into the setting; until then this raises
    ``posting_timezone_unset``."""
    configured = str(_read(db, POSTING_TIMEZONE, tenant_id))
    if not configured:
        raise PostingConfigRefused("posting_timezone_unset")
    return ZoneInfo(configured)


def resolve_display_timezone_name(db: Session, tenant_id: UUID) -> str:
    """Used ONLY by the enable command to seed ``posting_timezone`` from the
    tenant's display timezone once. The display zone must be an EXPLICIT tenant
    row: the settings-admin spec default ("UTC") is never accepted, so a zone is
    always chosen on purpose (a deployment seeds ``posting_timezone`` itself with
    ``SetFrozenPostingSetting``). A platform-scope row (``tenant_id`` NULL) is not
    adopted either: enable fails closed. Raises ``posting_timezone_unset``."""
    from dotmac_kernel.settings_models import DomainSetting, SettingDomain
    from dotmac_kernel.settings_resolver import (
        StrictSettingResolutionError,
        get_spec,
    )

    explicit = db.scalar(
        select(DomainSetting.id).where(
            DomainSetting.tenant_id == tenant_id,
            DomainSetting.domain == SettingDomain.display,
            DomainSetting.key == "timezone",
            DomainSetting.is_active.is_(True),
        )
    )
    if explicit is None:
        # fail closed: a PLATFORM-level display row (tenant_id NULL) is not
        # adopted either; the deployment seeds posting_timezone itself
        raise PostingConfigRefused(
            "posting_timezone_unset",
            "seed posting_timezone with SetFrozenPostingSetting; only an "
            "explicit tenant display.timezone row is adopted, never a "
            "platform-level one",
        )
    try:
        name = str(
            resolve_strict(
                db,
                get_spec(SettingDomain.display, "timezone"),
                scope=SettingScope.tenant(tenant_id),
            )
        )
        ZoneInfo(name)
    except (StrictSettingResolutionError, KeyError, ValueError, OSError) as exc:
        raise PostingConfigRefused("posting_timezone_unset") from exc
    return name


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
    "PostingRuntime",
    "PostingSettings",
    "SummaryInvalid",
    "WindowSummaryLike",
    "WindowSummarySource",
    "coerce_seal_summary",
    "coerce_window_summary",
    "ProjectionFloorPort",
    "UnprojectedFact",
    "effective_timezone",
    "resolve_display_timezone_name",
    "is_enabled",
    "load_settings",
    "read_rules",
]
