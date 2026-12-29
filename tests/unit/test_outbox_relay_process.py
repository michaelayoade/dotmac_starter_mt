"""Relay process settings, refusals and status file (no database)."""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotmac_kernel.config import RelaySettings
from dotmac_kernel.messaging import relay_process
from dotmac_kernel.messaging.handlers import EventHandler, EventHandlerRegistry
from dotmac_kernel.messaging.relay import ClaimedEvent


def test_limits_come_from_settings_and_claim_one_at_a_time(monkeypatch) -> None:
    monkeypatch.setenv("OUTBOX_RELAY_MAX_ATTEMPTS", "3")
    monkeypatch.setenv("OUTBOX_RELAY_LEASE_SECONDS", "90")
    policy = relay_process.policy_from(RelaySettings())
    assert (policy.batch_size, policy.max_attempts, policy.stale_lease_seconds) == (
        1,
        3,
        90,
    )


def test_an_assembly_without_handlers_is_refused() -> None:
    empty = SimpleNamespace(providers={"outbox.event_handlers": EventHandlerRegistry()})
    with pytest.raises(relay_process.RelayStartupError, match="no event handler"):
        relay_process.handlers_of(empty)
    with pytest.raises(relay_process.RelayStartupError, match="must be an"):
        relay_process.handlers_of(
            SimpleNamespace(providers={"outbox.event_handlers": {}})
        )


def test_database_url_is_read_from_a_file_and_required(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL_FILE", raising=False)
    with pytest.raises(relay_process.RelayStartupError):
        relay_process.database_url("DATABASE_URL")
    target = tmp_path / "dsn"
    target.write_text("postgresql+psycopg://app_user@db/x\n")
    monkeypatch.setenv("DATABASE_URL_FILE", str(target))
    assert relay_process.database_url("DATABASE_URL").endswith("@db/x")


class _Db:
    def __enter__(self):
        return self

    def __exit__(self, *args) -> None:
        return None

    def execute(self, *args, **kwargs) -> None:
        return None


def _relay(
    path: Path, monkeypatch, one_pass, *, stop=None, tenant=_Db, count=None
) -> None:
    """Run the loop with a stand-in for the claim until `one_pass` sets stop."""
    stop = stop or threading.Event()
    deadline = time.monotonic() + 10

    def run_once(**kwargs) -> int:
        one_pass(kwargs["transport"], stop)
        if time.monotonic() > deadline:
            stop.set()
        return 0

    monkeypatch.setattr(relay_process, "run_once_by_type", run_once)
    registry = EventHandlerRegistry()
    registry.register("a.b", EventHandler("h", lambda e, d: None))
    relay_process.run_relay(
        dispatcher_session_factory=_Db,
        tenant_session_factory=tenant,
        registry=registry,
        transport=SimpleNamespace(deliver=lambda e, d: None),
        worker_id="w-1",
        stop=stop,
        config=RelaySettings(status_path=str(path), poll_interval_seconds=0.01),
        count=count,
    )


def test_nothing_is_claimed_while_the_tenant_login_is_down(
    tmp_path: Path, monkeypatch
) -> None:
    claims: list[int] = []
    attempts: list[int] = []
    stop = threading.Event()

    class Down(_Db):
        def execute(self, *args, **kwargs) -> None:
            attempts.append(1)
            if len(attempts) >= 3:
                stop.set()
            raise ConnectionError

    _relay(
        tmp_path / "status",
        monkeypatch,
        lambda transport, stop: (claims.append(1), stop.set()),
        stop=stop,
        tenant=Down,
    )
    assert claims == [] and len(attempts) == 3
    assert not (tmp_path / "status").exists()


@pytest.mark.parametrize("hangs", [False, True])
def test_a_failing_or_hung_count_never_holds_up_delivery(
    tmp_path: Path, monkeypatch, hangs
) -> None:
    path = tmp_path / "status"
    release = threading.Event()
    passes: list[int] = []
    seen: list[dict] = []
    returned: list[int] = []

    def count() -> dict[str, int]:
        if hangs:
            release.wait(3)
            returned.append(1)
        raise PermissionError("no")

    def one_pass(transport, stop) -> None:
        passes.append(1)
        status = relay_process.read_status(path)
        if status and (status["parked_error"] or (hangs and len(passes) > 3)):
            seen.append({**status, "count_returned": bool(returned)})
            stop.set()

    _relay(path, monkeypatch, one_pass, count=count)
    release.set()
    if hangs:
        assert seen and not seen[0]["count_returned"]
    assert seen and seen[0]["parked"] is None
    assert seen[0]["parked_error"] == (None if hangs else "PermissionError")
    assert relay_process.status_is_fresh(path, max_age_seconds=60, now=time.time())


def test_delivery_failures_are_reported_apart_from_the_loop(
    tmp_path: Path,
) -> None:
    path = tmp_path / "status"
    status = relay_process._Status(path, "w-1")
    busy: list[object] = []

    def deliver(event, db) -> None:
        busy.append(relay_process.read_status(path)["busy_since"])
        if event.attempts:
            raise RuntimeError

    observed = relay_process._ObservedTransport(
        SimpleNamespace(deliver=deliver), status
    )
    event = ClaimedEvent(uuid.uuid4(), uuid.uuid4(), "a.b", {}, 1, None)
    with pytest.raises(RuntimeError):
        observed.deliver(event, None)  # type: ignore[arg-type]
    status.write()
    written = relay_process.read_status(path)
    assert busy[0] is not None and written["busy_since"] is None
    assert written["last_success_at"] is None
    assert written["consecutive_failures"] == 1
    assert getattr(observed, "completion_state", None) is None


def test_the_probe_needs_a_live_writer_and_a_recent_mark(tmp_path: Path) -> None:
    path = tmp_path / "status"

    def fresh(**payload) -> bool:
        path.write_text(json.dumps(payload))
        return relay_process.status_is_fresh(path, max_age_seconds=10, now=100)

    assert fresh(pid=os.getpid(), loop_at=95)
    assert fresh(pid=os.getpid(), loop_at=1, busy_since=95)
    assert not fresh(pid=os.getpid(), loop_at=1)
    assert not fresh(pid=2**30, loop_at=95)
    assert not fresh(loop_at=95)


def test_a_relay_that_refuses_to_start_leaves_no_earlier_status(
    tmp_path: Path, monkeypatch
) -> None:
    path = tmp_path / "status"
    path.write_text(json.dumps({"pid": os.getpid(), "loop_at": time.time()}))
    monkeypatch.setenv("OUTBOX_RELAY_STATUS_PATH", str(path))
    assert relay_process.main(["--assembly", "no_such_module:x"]) == 2
    assert relay_process.main(["--probe"]) == 1
    assert not path.exists()


def test_the_old_retention_variable_is_refused_not_ignored(
    monkeypatch, capsys, tmp_path: Path
) -> None:
    monkeypatch.setenv("OUTBOX_RELAY_STATUS_PATH", str(tmp_path / "status"))
    monkeypatch.setenv("OUTBOX_RELAY_COMPLETION_RETENTION_DAYS", "90")
    assert relay_process.main(["--assembly", "no_such_module:x"]) == 2
    assert "relay.completion_retention_days" in capsys.readouterr().err


def test_a_record_outlives_the_deferral_window(monkeypatch) -> None:
    monkeypatch.setattr(relay_process, "resolve", lambda db, spec, **_: 1)
    config = relay_process.RelaySettings(max_deferrals=25)
    kept = relay_process.completion_retention(config)
    assert kept(None) == timedelta(hours=25)
