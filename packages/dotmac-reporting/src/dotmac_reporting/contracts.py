"""Values and ports of the module: column types, and what an export tells."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import ColumnType, SourceColumn, SourceFilter
from sqlalchemy.orm import Session

EVENT_EXPORT_READY = "reporting.export_ready.v1"
EVENT_EXPORT_FAILED = "reporting.export_failed.v1"


@dataclass(frozen=True, slots=True)
class ReportEvent:
    event_type: str
    payload: Mapping[str, object]


@runtime_checkable
class EventPort(Protocol):
    def emit(self, db: Session, scope: TenantScope, event: ReportEvent) -> None: ...


__all__ = [
    "EVENT_EXPORT_FAILED",
    "EVENT_EXPORT_READY",
    "ColumnType",
    "EventPort",
    "ReportEvent",
    "SourceColumn",
    "SourceFilter",
]
