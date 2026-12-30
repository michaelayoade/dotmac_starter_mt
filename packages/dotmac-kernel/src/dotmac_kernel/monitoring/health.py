"""Live and ready, with named checks.

A module contributes a check with `register_check`: a function that returns a
true value when the thing it looks at is well, and returns a false one or raises
when it is not. Only the type of an exception is kept, never its text.

Each check has a time limit. One that is still running is not started again;
later callers wait for that run and get its answer.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

_NAME = re.compile(r"[a-z][a-z0-9_.]{0,39}")
OK = "ok"
FAILED = "failed"


@dataclass(frozen=True, slots=True)
class CheckResult:
    name: str
    state: str
    required: bool
    #: Since when the check has been in this state, in this process.
    since: datetime
    duration_ms: float
    #: An exception's type, `TimeLimit`, `NotRegistered`, or None.
    error: str | None


class _Run:
    def __init__(self, check: Callable[[], object]) -> None:
        self.check = check
        self.started = time.monotonic()
        self.outcome: list[str | None] = []
        self.finished: float | None = None
        self.thread = threading.Thread(target=self._call, daemon=True)

    def _call(self) -> None:
        try:
            self.outcome.append(None if self.check() else "Unwell")
        except BaseException as error:
            self.outcome.append(type(error).__name__)
        finally:
            self.finished = time.monotonic()


_checks: dict[str, Callable[[], object]] = {}
_running: dict[str, _Run] = {}
_states: dict[str, tuple[str, datetime]] = {}
_lock = threading.Lock()


def register_check(name: str, check: Callable[[], object]) -> None:
    if not _NAME.fullmatch(name):
        raise ValueError("a check name is a short lower-case word")
    if _checks.setdefault(name, check) is not check:
        raise ValueError(f"health check {name!r} is already registered")


def unregister_check(name: str) -> None:
    _checks.pop(name, None)
    _states.pop(name, None)
    _running.pop(f"check:{name}", None)


def database_check() -> bool:
    from sqlalchemy import text

    from dotmac_kernel.session_runtime import resolve_database_runtime

    with resolve_database_runtime().engine.connect() as connection:
        connection.execute(text("SELECT 1"))
    return True


def _start(key: str, check: Callable[[], object], reuse: float) -> _Run:
    with _lock:
        run = _running.get(key)
        if run is None or run.check is not check:
            current = False
        elif run.finished is None:
            current = run.thread.is_alive()
        else:
            current = time.monotonic() - run.finished < reuse
        if not current:
            run = _running[key] = _Run(check)
            run.thread.start()
    return run  # type: ignore[return-value]


def _answer(run: _Run, limit: float) -> tuple[str, str | None]:
    run.thread.join(max(run.started + limit - time.monotonic(), 0))
    if not run.outcome:
        return FAILED, "TimeLimit"
    error = run.outcome[0]
    return (OK, None) if error is None else (FAILED, error)


def run_check(
    key: str, check: Callable[[], object], limit: float, *, reuse: float = 0.0
) -> tuple[str, str | None]:
    """One check within its time limit. Callers that come while it runs share
    that run and its answer, and the answer is reused for `reuse` seconds: a
    caller is never told `failed` for being second, and probes do not pile up
    queries or threads."""
    return _answer(_start(key, check, reuse), limit)


def run_checks(
    required: Collection[str],
    limit: float,
    *,
    only: Collection[str] | None = None,
    extra: Mapping[str, Callable[[], object]] | None = None,
) -> list[CheckResult]:
    """Every registered and `extra` check (or `only` these), and every required
    name that has none. They run together, so the whole answer takes one time
    limit, not one each."""
    checks = {**_checks, **(extra or {})}
    names = set(checks) | set(required) if only is None else set(only)
    started = time.perf_counter()
    runs = {
        name: _start(f"check:{name}", checks[name], 0.0)
        for name in names
        if name in checks
    }
    results = []
    for name in sorted(names):
        state, error = (
            _answer(runs[name], limit) if name in runs else (FAILED, "NotRegistered")
        )
        duration = round((time.perf_counter() - started) * 1000, 2)
        previous = _states.get(name)
        if previous is None or previous[0] != state:
            previous = _states[name] = (state, datetime.now(UTC))
        results.append(
            CheckResult(name, state, name in required, previous[1], duration, error)
        )
    return results


register_check("database", database_check)


__all__ = [
    "FAILED",
    "OK",
    "CheckResult",
    "database_check",
    "register_check",
    "run_check",
    "run_checks",
    "unregister_check",
]
