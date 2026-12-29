"""The one collector of a server, and the alarms of the monitoring server.

The collector (Grafana Alloy) reads the apps on the internal network and pushes
out; nothing opens to the outside. It sends only the names listed here and the
logs of containers labelled for sending. Address, client certificate and key
are files the server's connection settings write; this renders no secret.

Its configuration belongs to the deployment. An app never writes it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from .errors import SpecError

#: Only these leave. An app's own extra names are a deployment setting.
ALLOWED_NAMES: Final[tuple[str, ...]] = (
    "up",
    "app_build_info",
    "app_health_lines",
    "app_health_read_timestamp_seconds",
    "application_readiness",
    "application_exceptions_total",
    "http_requests_total",
    "http_request_errors_total",
    "http_request_duration_seconds(_bucket|_count|_sum)?",
    "integration_requests_total",
    "integration_request_duration_seconds(_bucket|_count|_sum)?",
    "job_runs_total",
    "job_duration_seconds(_bucket|_count|_sum)?",
    "database_transaction_span(s)?_[a-z_]+",
    "sqlalchemy_pool_[a-z_]+",
    "postgres_[a-z_]+",
    "outbox_relay_[a-z_]+",
    "worker_metrics_exporter_up",
)
#: A container's logs are read only when it carries this label with "true".
LOG_LABEL: Final = "io.dotmac.logs"
_FILES: Final = "/etc/dotmac-monitoring"
_NAME: Final = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
_TARGET: Final = re.compile(r"^[A-Za-z0-9._-]+:\d{1,5}$")
_METRIC: Final = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*$")


@dataclass(frozen=True, slots=True)
class Scraped:
    """One process the collector asks for numbers."""

    job: str
    instance: str
    target: str

    def __post_init__(self) -> None:
        if not (_NAME.match(self.job) and _NAME.match(self.instance)):
            raise SpecError("a job and an instance are plain names")
        if not _TARGET.match(self.target):
            raise SpecError("a target is host:port")


def collector_config(
    server: str, scraped: Sequence[Scraped], extra_names: Sequence[str] = ()
) -> str:
    if not _NAME.match(server) or not scraped:
        raise SpecError("name the server and at least one app to read")
    if not all(_METRIC.match(name) for name in extra_names):
        raise SpecError("an extra name is a metric name, not a pattern")
    names = "|".join((*ALLOWED_NAMES, *extra_names))
    lines = [
        "// Generated. Do not edit.",
        'local.file "address" {',
        f'  filename = "{_FILES}/address"',
        "}",
        'prometheus.scrape "apps" {',
        "  targets = [",
    ]
    lines += [
        f'    {{ __address__ = "{each.target}", job = "{each.job}", '
        f'instance = "{each.instance}" }},'
        for each in scraped
    ]
    tls = [
        "    tls_config {",
        f'      cert_file = "{_FILES}/client.crt"',
        f'      key_file = "{_FILES}/client.key"',
        "    }",
    ]
    lines += [
        "  ]",
        '  bearer_token_file = "/etc/dotmac-monitoring/metrics-token"',
        "  forward_to = [prometheus.relabel.allowed.receiver]",
        "}",
        'prometheus.relabel "allowed" {',
        "  rule {",
        '    source_labels = ["__name__"]',
        f'    regex = "{names}"',
        '    action = "keep"',
        "  }",
        "  forward_to = [prometheus.remote_write.out.receiver]",
        "}",
        'prometheus.remote_write "out" {',
        f'  external_labels = {{ server = "{server}" }}',
        "  endpoint {",
        '    url = local.file.address.content + "/api/v1/write"',
        *tls,
        "  }",
        "  wal {",
        '    max_keepalive_time = "8h"',
        "  }",
        "}",
        'discovery.docker "here" {',
        '  host = "unix:///var/run/docker.sock"',
        "}",
        'discovery.relabel "labelled" {',
        "  targets = discovery.docker.here.targets",
        "  rule {",
        "    source_labels = "
        f'["__meta_docker_container_label_{LOG_LABEL.replace(".", "_")}"]',
        '    regex = "true"',
        '    action = "keep"',
        "  }",
        "  rule {",
        '    source_labels = ["__meta_docker_container_label_com_docker_compose_'
        'service"]',
        '    target_label = "service"',
        "  }",
        "}",
        'loki.source.docker "apps" {',
        '  host = "unix:///var/run/docker.sock"',
        "  targets = discovery.relabel.labelled.output",
        f'  labels = {{ host = "{server}" }}',
        "  forward_to = [loki.write.out.receiver]",
        "}",
        'loki.write "out" {',
        "  endpoint {",
        '    url = local.file.address.content + "/loki/api/v1/push"',
        *tls,
        "  }",
        "}",
    ]
    return "\n".join(lines) + "\n"


def central_rules(expected: Sequence[str]) -> str:
    """The rules the monitoring server loads. `expected` is the list of apps
    that must be heard from: the only way a silent server is noticed."""
    if not expected or not all(_NAME.match(name) for name in expected):
        raise SpecError("list the instances that are expected to report")
    bad = 'app_health_lines{{alarm="{alarm}",state="{state}"}} > 0'
    rules: list[tuple[str, str, str, str]] = []
    for alarm, name in (("now", "Now"), ("workday", "Workday")):
        rules.append(
            (
                f"HealthNotWorking{name}",
                bad.format(alarm=alarm, state="not_working"),
                "5m",
                alarm,
            )
        )
        rules.append(
            (
                f"HealthNotKnown{name}",
                bad.format(alarm=alarm, state="unknown"),
                "1h",
                alarm,
            )
        )
    rules += [
        (
            "HealthReadingTooOld",
            "time() - app_health_read_timestamp_seconds > 900",
            "5m",
            "now",
        ),
        ("AppNotAnswering", "up == 0", "5m", "now"),
    ]
    rules += [
        ("AppNotHeardFrom", f'absent_over_time(up{{instance="{i}"}}[10m])', "1m", "now")
        for i in expected
    ]
    lines = ["groups:", "  - name: dotmac-apps", "    rules:"]
    for name, expression, lasting, alarm in rules:
        lines += [
            f"      - alert: {name}",
            f"        expr: '{expression}'",
            f"        for: {lasting}",
            "        labels:",
            f"          alarm: {alarm}",
        ]
    return "\n".join(lines) + "\n"


def central_dashboard() -> str:
    """One dashboard for every app, from the same figures as the rules. It names
    no app: the instances are whatever reports."""
    panels = (
        (
            "Not working",
            "sum by (instance, section) " '(app_health_lines{state="not_working"}) > 0',
            "table",
        ),
        (
            "Not known",
            "sum by (instance, section) " '(app_health_lines{state="unknown"}) > 0',
            "table",
        ),
        (
            "Age of the health reading",
            "time() - app_health_read_timestamp_seconds",
            "timeseries",
        ),
        ("Answering", "up", "timeseries"),
    )
    return (
        json.dumps(
            {
                "uid": "dotmac-apps",
                "title": "Dotmac apps",
                "schemaVersion": 39,
                "templating": {
                    "list": [
                        {"name": "ds", "type": "datasource", "query": "prometheus"}
                    ]
                },
                "panels": [
                    {
                        "id": number,
                        "title": title,
                        "type": kind,
                        "datasource": {"type": "prometheus", "uid": "${ds}"},
                        "gridPos": {
                            "h": 9,
                            "w": 12,
                            "x": 12 * ((number - 1) % 2),
                            "y": 9 * ((number - 1) // 2),
                        },
                        "targets": [
                            {
                                "refId": "A",
                                "expr": expression,
                                "instant": kind == "table",
                                "format": "table" if kind == "table" else "time_series",
                            }
                        ],
                    }
                    for number, (title, expression, kind) in enumerate(panels, 1)
                ],
            },
            indent=2,
        )
        + "\n"
    )


__all__ = [
    "ALLOWED_NAMES",
    "LOG_LABEL",
    "Scraped",
    "central_dashboard",
    "central_rules",
    "collector_config",
]
