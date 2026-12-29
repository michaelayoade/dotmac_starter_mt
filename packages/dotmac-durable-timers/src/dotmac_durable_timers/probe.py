"""Health probe commands for the deploy health check (no network, no database).

    python -m dotmac_durable_timers.probe ping --max-age 45
    python -m dotmac_durable_timers.probe tick --max-age 300

``ping`` (worker-ping) passes while the runner process is alive: the heartbeat
file's ``alive_at`` is recent and its pid still exists.  ``tick``
(scheduler-tick) passes while reconcile passes keep finishing without a tenant
failure (``tick_at`` recent) AND drain passes keep returning without raising
(``drain_ok_at`` recent).  ``lanes`` warns when a lane's oldest due run has
waited longer than its setting, when a lane with due work is not served by this
runner, or when children cannot start; it is a warning for operators, not a
reason to restart.  Exit 0 healthy, 1 unhealthy (the reason goes to stderr).
The probe is
the one module that reads the clock for this purpose.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from datetime import UTC, datetime

from dotmac_durable_timers.heartbeat import DEFAULT_PATH, read_heartbeat

EXIT_UNHEALTHY = 1


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def check(command: str, path: str, max_age: float, *, now: float) -> str | None:
    """None when healthy, otherwise the reason it is not."""
    try:
        state = read_heartbeat(path)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return f"no readable heartbeat at {path!r}: {type(exc).__name__}"
    if command == "ping":
        if now - state.alive_at > max_age:
            return f"runner not alive: last beat {now - state.alive_at:.0f}s ago"
        if not _pid_alive(state.pid):
            return f"runner pid {state.pid} no longer exists"
        return None
    if state.tick_at is None:
        return "no reconcile pass has finished yet"
    if now - state.tick_at > max_age:
        age = now - state.tick_at
        return f"scheduler stalled: last clean reconcile {age:.0f}s ago"
    if state.drain_ok_at is None:
        return "no drain pass has succeeded yet"
    if now - state.drain_ok_at > max_age:
        age = now - state.drain_ok_at
        return f"drain failing: last clean drain {age:.0f}s ago"
    return None


def lane_warnings(path: str) -> list[str]:
    """Due work that is not being served, and children that cannot start."""
    try:
        tasks = read_heartbeat(path).tasks
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return [f"no readable heartbeat at {path!r}: {type(exc).__name__}"]
    warnings: list[str] = []
    if tasks.get("platform_fault"):
        warnings.append(f"platform work is failing: {tasks['platform_fault']}")
    if tasks.get("child_failures"):
        warnings.append("children cannot start")
    if tasks.get("settings_refused"):
        warnings.append(f"new settings refused: {tasks['settings_refused']}")
    lanes = tasks.get("lanes")
    for name, lane in sorted(lanes.items() if isinstance(lanes, dict) else []):
        if not lane["waiting"]:
            continue
        waited = lane["oldest_due_seconds"]
        if not lane["served"]:
            warnings.append(
                f"lane {name}: due work, waiting {waited}s, not served by this runner"
            )
        elif waited > lane["max_wait_seconds"]:
            warnings.append(f"lane {name}: oldest due run has waited {waited}s")
    return warnings


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m dotmac_durable_timers.probe")
    parser.add_argument("command", choices=("ping", "tick", "lanes"))
    parser.add_argument("--heartbeat-file", default=DEFAULT_PATH)
    parser.add_argument("--max-age", type=float, default=None)
    args = parser.parse_args(argv)
    max_age = (
        args.max_age
        if args.max_age is not None
        else (45.0 if args.command == "ping" else 300.0)
    )
    if args.command == "lanes":
        warnings = lane_warnings(args.heartbeat_file)
        for warning in warnings:
            print(f"warning: {warning}", file=sys.stderr)
        return EXIT_UNHEALTHY if warnings else 0
    reason = check(
        args.command,
        args.heartbeat_file,
        max_age,
        now=datetime.now(UTC).timestamp(),
    )
    if reason is None:
        return 0
    print(f"unhealthy: {reason}", file=sys.stderr)
    return EXIT_UNHEALTHY


if __name__ == "__main__":
    raise SystemExit(main())
