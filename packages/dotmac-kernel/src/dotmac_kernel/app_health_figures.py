"""The health page's lines as figures, so that one declaration gives both the
line and the alarm.

When the numbers are asked for, and at most every five minutes, every section
is read as the page reads it. Only counts leave: how many lines of a section
are in each state, never a name or a value. Organisation sections are counted
where the app serves one organisation; where it serves several, only the
sections about the whole installation are.
"""

from __future__ import annotations

import time
from collections import Counter
from typing import Any

from dotmac_kernel.app_health import (
    NOT_WORKING,
    UNKNOWN,
    WORKING,
    ReadSection,
    read_deployment_sections,
    read_sections,
)
from dotmac_kernel.app_keys import outside_paused
from dotmac_kernel.monitoring.metrics import metric, register_sampler
from dotmac_kernel.session_runtime import resolve_database_runtime

EVERY_SECONDS = 300
_STATES = (WORKING, NOT_WORKING, UNKNOWN)


def counts(sections: list[ReadSection]) -> dict[tuple[str, str, str], int]:
    """(section, state, alarm) to the number of lines, zeros included. A
    section not read here counts as one line not known."""
    found: dict[tuple[str, str, str], int] = {}
    for item in sections:
        states = Counter(line.state for line in item.lines)
        if item.elsewhere:
            states = Counter({UNKNOWN: 1})
        for state in _STATES:
            key = (item.section.code, state, item.section.alarm or "none")
            found[key] = states[state]
    return found


def _read(app: Any) -> list[ReadSection]:
    from dotmac_kernel.tenancy import bound_single_tenant

    tenant = bound_single_tenant()
    if tenant is None:
        return read_deployment_sections(app)
    return read_sections(app, tenant.id)


class _Figures:
    def __init__(self, app: Any) -> None:
        self.app = app
        self.next = 0.0

    def __call__(self) -> None:
        if time.monotonic() < self.next:
            return
        self.next = time.monotonic() + EVERY_SECONDS
        # 0 or 1, no labels: this database waits to be confirmed (D-1558).
        with resolve_database_runtime().platform_session() as db:
            paused = outside_paused(db)
        metric(
            "Gauge",
            "outside_work_paused",
            "1 while outside work waits on this database",
            (),
            multiprocess_mode="mostrecent",
        ).set(int(paused))
        lines = metric(
            "Gauge",
            "app_health_lines",
            "Lines of the health page, by section, state and alarm",
            ("section", "state", "alarm"),
            multiprocess_mode="mostrecent",
        )
        for (section, state, alarm), number in counts(_read(self.app)).items():
            lines.labels(section, state, alarm).set(number)
        metric(
            "Gauge",
            "app_health_read_timestamp_seconds",
            "When the health page's lines were last read",
            (),
            multiprocess_mode="mostrecent",
        ).set(time.time())


def install_health_figures(app: Any) -> None:
    register_sampler(_Figures(app))


__all__ = ["EVERY_SECONDS", "counts", "install_health_figures"]
