"""The monitoring values in force, as rows for the settings screen.

Read-only: they come from the environment and are read once, at start.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from dotmac_kernel.monitoring.health import CheckResult, run_checks
from dotmac_kernel.monitoring.settings import MonitoringSettings

_LABELS: tuple[tuple[str, str], ...] = (
    ("service_name", "Service name"),
    ("log_tag", "Log tag"),
    ("log_level", "Log level"),
    ("log_fields", "Extra log fields"),
    ("log_codes", "Extra log codes"),
    ("log_record_types", "Record types"),
    ("log_exception_messages", "Exception messages"),
    ("quiet_paths", "Quiet paths"),
    ("request_message", "Request message"),
    ("request_failed_message", "Failed request message"),
    ("metrics_enabled", "Metrics"),
    ("metrics_token", "Metrics token"),
    ("metrics_open", "Open metrics"),
    ("unmeasured_paths", "Unmeasured paths"),
    ("unknown_path_label", "Unknown path label"),
    ("http_buckets", "Latency buckets"),
    ("health_enabled", "Health checks"),
    ("health_reuse_seconds", "Probe answer reuse"),
    ("log_queue_lines", "Log queue"),
    ("metrics_tenant_labels", "Tenant labels"),
    ("required_checks", "Required checks"),
    ("check_timeout_seconds", "Check time limit"),
    ("health_section_timeout_seconds", "Health page part time limit"),
    ("health_sign_max_age_seconds", "Oldest sign of life"),
    ("health_clock_tolerance_seconds", "Clock difference allowed"),
    ("health_max_connections", "Health page connections"),
    ("backup_status_file", "Backup status file"),
    ("job_buckets", "Job duration buckets"),
    ("errors_address_file", "Error report address file"),
    ("tracing_enabled", "Tracing"),
    ("tracing_endpoint", "Trace address"),
    ("tracing_sample_ratio", "Trace share"),
    ("worker_metrics_port", "Worker metrics port"),
    ("worker_metrics_address", "Worker metrics address"),
    ("slow_transaction_seconds", "Slow transaction limit"),
    ("version", "Version"),
    ("revision", "Revision"),
    ("environment", "Environment"),
)


@dataclass(frozen=True, slots=True)
class MonitoringValue:
    name: str
    label: str
    value: str
    #: Whether this deployment set it, rather than the default applying.
    given: bool


def monitoring_values(settings: MonitoringSettings) -> tuple[MonitoringValue, ...]:
    rows = []
    for name, label in _LABELS:
        raw = getattr(settings, name)
        if name in (
            "metrics_token",
            "tracing_endpoint",
            "backup_status_file",
        ):
            # Whether there is one, never what it is: it can hold a key.
            text = "Set" if raw else "None"
        elif isinstance(raw, bool):
            text = "On" if raw else "Off"
        else:
            text = "None" if raw is None else str(raw) or "None"
        given = name in settings.model_fields_set
        rows.append(MonitoringValue(name, label, text, given))
    return tuple(rows)


def monitoring_checks(
    app: Any, settings: MonitoringSettings | None
) -> list[CheckResult]:
    """Each health check as it is now: state, since when, the kind of error.
    Behind sign-in: the public probes say only ok or failed."""
    if settings is None or not settings.health_enabled:
        return []
    own = getattr(app.state, "monitoring_readiness", {})
    return run_checks(
        settings.required_check_set | set(own),
        settings.check_timeout_seconds,
        extra=own,
    )


__all__ = [
    "MonitoringValue",
    "monitoring_checks",
    "monitoring_values",
]
