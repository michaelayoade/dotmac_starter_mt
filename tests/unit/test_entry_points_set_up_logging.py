"""The log set-up runs first in every kind of entry point.

The set-up is made to stop the program, with a bad environment and no
arguments: an entry point that did anything else first would fail another way.
"""

from __future__ import annotations

import runpy
from collections.abc import Callable
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


class _SetUp(Exception):
    pass


def _stop(*args: object, **kwargs: object) -> None:
    raise _SetUp


def _load(path: str) -> dict[str, object]:
    return runpy.run_path(str(ROOT / path), run_name="entry_under_test")


def _web_server() -> None:
    from app.runtime import main

    main([])


def _web_application() -> None:
    _load("app/main.py")


def _worker() -> None:
    from dotmac_kernel.messaging.relay_process import main

    main([])


def _platform_worker() -> None:
    _load("scripts/run_platform_relay.py")["main"]()  # type: ignore[operator]


def _scheduler() -> None:
    from dotmac_durable_timers.run import main

    main([])


def _command_line() -> None:
    _load("scripts/create_platform_admin.py")["main"]()  # type: ignore[operator]


def _operator_command() -> None:
    _load("scripts/requeue_dead_dispatch.py")["main"]([])  # type: ignore[operator]


def _migrations() -> None:
    _load("alembic/env.py")


@pytest.mark.parametrize(
    "entry",
    [
        _web_server,
        _web_application,
        _worker,
        _platform_worker,
        _scheduler,
        _command_line,
        _operator_command,
        _migrations,
    ],
    ids=lambda entry: entry.__name__.strip("_"),
)
def test_the_set_up_comes_first(
    entry: Callable[[], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("dotmac_kernel.monitoring.logs.ensure_logging", _stop)
    monkeypatch.setattr("dotmac_kernel.monitoring.install_logging", _stop)
    with pytest.raises(_SetUp):
        entry()
