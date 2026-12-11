"""Health observations raised by the posting intake (GAP-7 A2).

Accounting never imports the platform-health module (ADR-0006 s2). The adopting
assembly binds a :class:`PostingHealthSink` (the same shape as the durable-timers
``JobHealthSink`` port); an observation is a stable code plus counts and code-only
detail. It never carries a payload, an amount, an account or an exception text.

Observations are for the operator's monitoring, not a staff queue: a refused row
or a window mismatch is an integrity alarm, and everything that can heal does so
by retry or redelivery. A sink must be idempotent on ``key`` (an observation can
be raised again by every retry pass until the condition clears).

Sink failures are logged and swallowed: a health emitter that is down must never
stop a financial posting or roll back an intake row.
"""

from __future__ import annotations

import enum
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final, Protocol, runtime_checkable
from uuid import UUID

logger = logging.getLogger("dotmac_accounting.posting_health")

HEALTH_SINK_PROVIDER_KEY: Final = "accounting.posting_health_sink"


class ObservationSeverity(enum.StrEnum):
    WARNING = "warning"
    CRITICAL = "critical"


class ObservationCode(enum.StrEnum):
    #: A row was refused (an integrity alarm: a Finance decision is needed).
    INTAKE_REFUSED = "posting_intake_refused"
    #: The same identity arrived with a different consequence digest.
    INTAKE_CONFLICT = "posting_intake_conflict"
    #: A payload failed the wire contract and created no row.
    PAYLOAD_REJECTED = "posting_payload_rejected"
    #: A UTC-day window's producer and intake sides differ after its settle time.
    WINDOW_MISMATCH = "posting_window_mismatch"
    #: An opening seal statement does not reconcile with the intake's rows.
    OPENING_SEAL_MISMATCH = "posting_opening_seal_mismatch"
    #: A row waits because its currency is not the functional currency.
    FX_UNSUPPORTED = "posting_fx_unsupported"
    #: A summary read through a producer port failed validation (code only).
    SUMMARY_INVALID = "posting_summary_invalid"
    #: One row (or seal pull) raised an unexpected error; it was rolled back,
    #: backed off and the pass carried on. Detail names the exception class only.
    ROW_ERROR = "posting_row_error"
    #: Rows have waited beyond the stale threshold (they still retry).
    WAITING_STALE = "posting_waiting_stale"


@dataclass(frozen=True, slots=True)
class PostingObservation:
    code: ObservationCode
    severity: ObservationSeverity
    tenant_id: UUID
    owner: str
    #: Dedupe key: stable for the same condition, so a re-raise is idempotent.
    key: str
    count: int = 1
    #: Code-only detail (identity parts, reason codes). Never a payload value.
    detail: Mapping[str, str | int] = field(default_factory=dict)


@runtime_checkable
class PostingHealthSink(Protocol):
    def observe(self, observation: PostingObservation) -> None: ...


class LoggingHealthSink:
    """Log-only sink: an explicit, visible choice, never a default."""

    def observe(self, observation: PostingObservation) -> None:
        logger.warning(
            "posting observation code=%s severity=%s tenant=%s owner=%s key=%s "
            "count=%s detail=%s",
            observation.code.value,
            observation.severity.value,
            observation.tenant_id,
            observation.owner,
            observation.key,
            observation.count,
            dict(observation.detail),
        )


class RecordingHealthSink:
    """In-memory sink for tests and rehearsals."""

    def __init__(self) -> None:
        self.observations: list[PostingObservation] = []

    def observe(self, observation: PostingObservation) -> None:
        self.observations.append(observation)

    def codes(self) -> list[str]:
        return [o.code.value for o in self.observations]


def emit(sink: PostingHealthSink | None, observation: PostingObservation) -> None:
    """Raise ``observation`` on ``sink``; never raises."""
    if sink is None:
        return
    try:
        sink.observe(observation)
    except Exception:  # pragma: no cover - defensive: see module docstring
        logger.exception("posting health sink failed for %s", observation.code.value)


__all__ = [
    "HEALTH_SINK_PROVIDER_KEY",
    "LoggingHealthSink",
    "ObservationCode",
    "ObservationSeverity",
    "PostingHealthSink",
    "PostingObservation",
    "RecordingHealthSink",
    "emit",
]
