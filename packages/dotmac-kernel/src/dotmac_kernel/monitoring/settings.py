"""One typed settings object for monitoring, read from the environment.

They are read once, at start. A change takes effect when the process restarts.

The names are `MONITORING_<FIELD>`. An app that already has other names gives
one lookup table (field -> its own name), so no server file has to change.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from dotmac_kernel.config import SettingsError
from dotmac_kernel.monitoring.redaction import (
    DECLARED_CODES,
    RELEASE_VALUE,
    is_sensitive_name,
)

_PREFIX = "MONITORING_"
_TOKEN_NAME = "METRICS_TOKEN"  # noqa: S105 -- the name of the variable


def _env_name(field: str) -> str:
    if field.lower() == "metrics_token":
        return _TOKEN_NAME
    return _PREFIX + field.upper()


_CODE = re.compile(r"[a-z][a-z0-9_.-]{0,39}")
_TYPE = re.compile(r"[a-z][a-z_]{0,31}")
_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})


def _items(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in value.split(",") if part.strip())


class MonitoringSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=_PREFIX, extra="ignore", frozen=True, populate_by_name=True
    )

    service_name: str
    #: The `app` value on every log line. Empty means the service name.
    log_tag: str = ""
    log_level: str = "INFO"
    #: Extra log field names this app may emit, comma-separated.
    log_fields: str = ""
    #: Extra words allowed as values, such as provider names, comma-separated.
    log_codes: str = ""
    #: Record types whose ids may be written as `<type>:<id>`, comma-separated.
    log_record_types: str = ""
    #: Exception messages often carry values, so only the type and the place
    #: are logged unless this is on. Even then they are redacted.
    log_exception_messages: bool = False
    #: Off by default. On, it needs the `metrics` extra or the start is refused.
    metrics_enabled: bool = False
    #: The bearer token for `/metrics` and for health details.
    #: Read from `METRICS_TOKEN`, the name the deploy file supplies.
    metrics_token: SecretStr | None = Field(default=None, validation_alias=_TOKEN_NAME)
    #: With no token, answer anyone rather than loopback only.
    metrics_open: bool = False
    #: Paths that are not measured, comma-separated.
    unmeasured_paths: str = ""
    #: The path label for a request that matched no route.
    unknown_path_label: str = "<unmatched>"
    #: Latency bucket limits in seconds, comma-separated. Empty: the library's.
    http_buckets: str = ""
    #: The public probes: `/health/live`, `/health/ready` and modules' own.
    health_enabled: bool = True
    #: Job duration limits in seconds. Jobs run far longer than requests, so
    #: the largest must reach past every alert on their duration.
    job_buckets: str = "0.1,0.25,0.5,1,2.5,5,10,30,60,120,300,600,1800,3600"
    #: Where the integrator writes the error-report address chosen on the
    #: connections page. Every process of the app must see the same file.
    errors_address_file: str = "var/error-reports.json"
    #: Off by default. On, it needs the `tracing` extra or the start is refused.
    tracing_enabled: bool = False
    #: The OTLP/HTTP trace address. Empty: the library's own.
    tracing_endpoint: str = ""
    #: The share of new traces kept, from 0 to 1.
    tracing_sample_ratio: float = 1.0
    #: A worker's or relay's metrics port. None: no port.
    worker_metrics_port: int | None = None
    #: What that port listens on. Keep it on a private network.
    worker_metrics_address: str = "127.0.0.1"
    #: A transaction open longer than this is counted as slow.
    slow_transaction_seconds: float = 30.0
    #: How long a probe's answer is reused.
    health_reuse_seconds: float = 2.0
    #: Log lines held while the output is not being read; more are dropped.
    log_queue_lines: int = 1000
    #: Most organisations a module metric may label. 0: no tenant label at all.
    metrics_tenant_labels: int = 0
    #: Checks that must pass for `/health/ready` to answer 200.
    required_checks: str = "database"
    check_timeout_seconds: float = 2.0
    #: The health page: how long each part may take to answer, how old a sign of
    #: life may be before the part is "not known", how far ahead of this clock a
    #: time may be, how many connections the page holds at once, and the status
    #: file of the backup checker.
    health_section_timeout_seconds: float = Field(default=2.0, gt=0, le=30)
    health_sign_max_age_seconds: int = Field(default=900, ge=1)
    health_clock_tolerance_seconds: int = Field(default=300, ge=0, le=3600)
    health_max_connections: int = Field(default=2, ge=1, le=20)
    backup_status_file: str = ""
    version: str = "unknown"
    revision: str = "unknown"
    environment: str = "unknown"
    #: Requests to these paths are not logged when they succeed.
    quiet_paths: str = "/health,/health/live,/health/ready,/metrics"
    request_message: str = "request"
    #: Used for a status of 500 or more. Empty means `request_message`.
    request_failed_message: str = ""

    @field_validator("service_name")
    @classmethod
    def _named(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be empty")
        return value.strip()

    @field_validator("metrics_token", mode="before")
    @classmethod
    def _token(cls, value: object) -> object:
        text = value.get_secret_value() if isinstance(value, SecretStr) else value
        if text is None:
            return None
        if isinstance(text, str):
            text = text.strip()
            if not text:
                return None
        if not isinstance(text, str) or len(text) < 16 or not text.isascii():
            raise ValueError("must be at least 16 plain characters")
        return text

    @field_validator("version", "revision", "environment")
    @classmethod
    def _release(cls, value: str) -> str:
        if not RELEASE_VALUE.fullmatch(value):
            raise ValueError("is a short word without spaces")
        return value

    @field_validator("unknown_path_label")
    @classmethod
    def _label(cls, value: str) -> str:
        if not re.fullmatch(r"[\w<>/-]{1,40}", value):
            raise ValueError("is a short word without spaces")
        return value

    @field_validator("worker_metrics_port")
    @classmethod
    def _port(cls, value: int | None) -> int | None:
        if value is not None and not 0 <= value <= 65535:
            raise ValueError("must be a port number")
        return value

    @field_validator("tracing_sample_ratio")
    @classmethod
    def _ratio(cls, value: float) -> float:
        if not 0 <= value <= 1:
            raise ValueError("must be from 0 to 1")
        return value

    @field_validator("slow_transaction_seconds")
    @classmethod
    def _slow(cls, value: float) -> float:
        if not 0 < value <= 3600:
            raise ValueError("must be above 0 and at most 3600")
        return value

    @field_validator("health_reuse_seconds")
    @classmethod
    def _reuse(cls, value: float) -> float:
        if not 0 <= value <= 60:
            raise ValueError("must be from 0 to 60")
        return value

    @field_validator("log_queue_lines")
    @classmethod
    def _queue(cls, value: int) -> int:
        if not 10 <= value <= 100_000:
            raise ValueError("must be from 10 to 100000")
        return value

    @field_validator("metrics_tenant_labels")
    @classmethod
    def _tenants(cls, value: int) -> int:
        if not 0 <= value <= 10_000:
            raise ValueError("must be from 0 to 10000")
        return value

    @field_validator("check_timeout_seconds")
    @classmethod
    def _limit(cls, value: float) -> float:
        if not 0 < value <= 30:
            raise ValueError("must be above 0 and at most 30")
        return value

    @field_validator("http_buckets")
    @classmethod
    def _buckets(cls, value: str) -> str:
        limits = [float(item) for item in _items(value)]
        if limits != sorted(set(limits)) or any(not 0 < x < 3600 for x in limits):
            raise ValueError("rising numbers of seconds")
        return value

    @field_validator("job_buckets")
    @classmethod
    def _job_buckets(cls, value: str) -> str:
        limits = [float(item) for item in _items(value)]
        if limits != sorted(set(limits)) or any(not 0 < x <= 86400 for x in limits):
            raise ValueError("rising numbers of seconds")
        if not limits or limits[-1] < 600:
            raise ValueError("the largest must be at least 600")
        return value

    @field_validator("log_level")
    @classmethod
    def _level(cls, value: str) -> str:
        if value.upper() not in _LEVELS:
            raise ValueError(f"must be one of {', '.join(sorted(_LEVELS))}")
        return value.upper()

    @field_validator("log_fields")
    @classmethod
    def _fields(cls, value: str) -> str:
        if any(is_sensitive_name(name) for name in _items(value)):
            raise ValueError("names a field that is always redacted")
        return value

    @field_validator("log_codes")
    @classmethod
    def _codes(cls, value: str) -> str:
        if not all(_CODE.fullmatch(code) for code in _items(value)):
            raise ValueError("each code is a short lower-case word")
        return value

    @field_validator("log_record_types")
    @classmethod
    def _types(cls, value: str) -> str:
        if not all(
            _TYPE.fullmatch(name) and not is_sensitive_name(name)
            for name in _items(value)
        ):
            raise ValueError("each record type is a lower-case name that is not secret")
        return value

    @property
    def record_type_set(self) -> frozenset[str]:
        return frozenset(_items(self.log_record_types))

    @property
    def http_bucket_list(self) -> tuple[float, ...]:
        return tuple(float(item) for item in _items(self.http_buckets))

    @property
    def job_bucket_list(self) -> tuple[float, ...]:
        return tuple(float(item) for item in _items(self.job_buckets))

    @property
    def unmeasured_path_set(self) -> frozenset[str]:
        return frozenset(_items(self.unmeasured_paths))

    @property
    def required_check_set(self) -> frozenset[str]:
        return frozenset(_items(self.required_checks))

    @property
    def tag(self) -> str:
        return self.log_tag or self.service_name

    @property
    def extra_log_fields(self) -> frozenset[str]:
        return frozenset(_items(self.log_fields))

    @property
    def code_set(self) -> frozenset[str]:
        return DECLARED_CODES | frozenset(_items(self.log_codes))

    @property
    def quiet_path_set(self) -> frozenset[str]:
        return frozenset(_items(self.quiet_paths))

    @classmethod
    def load(
        cls,
        names: Mapping[str, str] | None = None,
        *,
        defaults: Mapping[str, str] | None = None,
    ) -> MonitoringSettings:
        """Read the environment. `MONITORING_*` wins over the app's own name,
        which wins over `defaults`."""
        present = {key.upper() for key in os.environ}
        given: dict[str, str] = {}
        for field in cls.model_fields:
            if _env_name(field) in present:
                continue
            other = (names or {}).get(field)
            if other and other in os.environ:
                given[field] = os.environ[other]
            elif defaults and field in defaults:
                given[field] = defaults[field]
        try:
            return cls(**given)  # type: ignore[arg-type]
        except ValidationError as exc:
            problems = "; ".join(
                f"{_env_name('_'.join(str(p) for p in error['loc']))}: "
                f"{error['msg']}"
                for error in exc.errors(
                    include_input=False, include_url=False, include_context=False
                )
            )
            # `from None`: the chained pydantic error carries the value.
            raise SettingsError(f"invalid setting {problems}") from None


__all__ = [
    "MonitoringSettings",
]
