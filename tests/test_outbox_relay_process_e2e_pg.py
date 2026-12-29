"""The relay PROCESS against real PostgreSQL, started as an application would.

Every start here gives the two database URLs only as `*_FILE` paths.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from dotmac_kernel.idempotency_models import IdempotencyRecord
from dotmac_kernel.messaging.relay_process import read_status
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from tests.outbox_relay_assembly import (
    CRASH,
    CRASH_EXIT,
    DECLARED,
    ECHO,
    ORPHAN,
    OWN,
    SLOW,
)

ROOT = Path(__file__).resolve().parents[1]
_URL_VARIABLES = (
    "DATABASE_URL",
    "PLATFORM_DATABASE_URL",
    "MIGRATION_DATABASE_URL",
    "RELAY_DISPATCHER_DATABASE_URL",
)


def _url_as(user: str) -> str:
    base = os.getenv("TEST_DATABASE_URL")
    if not base:
        pytest.skip("TEST_DATABASE_URL not set — these tests need Postgres")
    scheme_userhost, _, db = base.rpartition("/")
    scheme, _, userhost = scheme_userhost.partition("://")
    host = userhost.rpartition("@")[2]
    return f"{scheme}://{user}@{host}/{db}"


class Relay:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.status = directory / "status"
        self.log = directory / "relay.log"
        self.processes: list[subprocess.Popen] = []
        dispatcher = directory / "dispatcher.url"
        tenant = directory / "tenant.url"
        dispatcher.write_text(_url_as("outbox_dispatcher"))
        tenant.write_text(_url_as("app_user"))
        self.env = {k: v for k, v in os.environ.items() if k not in _URL_VARIABLES}
        self.env.update(
            {
                # Unstated is production, which demands an app key.
                "ENVIRONMENT": "test",
                "RELAY_DISPATCHER_DATABASE_URL_FILE": str(dispatcher),
                "DATABASE_URL_FILE": str(tenant),
                "RELAY_TEST_DIR": str(directory),
                "OUTBOX_RELAY_STATUS_PATH": str(self.status),
                "OUTBOX_RELAY_MAX_ATTEMPTS": "3",
                "OUTBOX_RELAY_POLL_INTERVAL_SECONDS": "0.1",
                "OUTBOX_RELAY_PARKED_INTERVAL_SECONDS": "0.2",
            }
        )

    def command(self, *args: str) -> list[str]:
        return [sys.executable, "-m", "dotmac_kernel.messaging.relay_process", *args]

    def start(self, assembly: str = "assembly") -> subprocess.Popen:
        with self.log.open("a") as log:
            process = subprocess.Popen(  # noqa: S603 - fixed argv
                self.command("--assembly", f"tests.outbox_relay_assembly:{assembly}"),
                cwd=ROOT,
                env=self.env,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        self.processes.append(process)
        return process

    def wait_for(self, predicate, process: subprocess.Popen | None = None) -> None:
        deadline = time.monotonic() + 60
        while not predicate():
            if process is not None and process.poll() is not None:
                pytest.fail(f"relay exited:\n{self.log.read_text()}")
            if time.monotonic() > deadline:
                pytest.fail(f"timed out:\n{self.log.read_text()}")
            time.sleep(0.05)

    def stop(self, process: subprocess.Popen) -> None:
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=30) == 0, self.log.read_text()


@pytest.fixture
def relay(tmp_path: Path):
    harness = Relay(tmp_path)
    yield harness
    for process in harness.processes:
        if process.poll() is None:
            process.kill()
            process.wait()


@pytest.fixture
def cleanup(admin_session: Session, tenant_a):
    yield
    admin_session.rollback()
    for table in ("outbox_events", "idempotency_records"):
        admin_session.execute(
            text(f"DELETE FROM {table} WHERE tenant_id = :t"),  # noqa: S608
            {"t": str(tenant_a.id)},
        )
    admin_session.commit()


def _seed(admin_session: Session, tenant_id, event_type: str) -> uuid.UUID:
    eid = uuid.uuid4()
    admin_session.execute(
        text(
            "INSERT INTO outbox_events (id, tenant_id, event_type, status) "
            "VALUES (:i, :t, :e, 'pending')"
        ),
        {"i": str(eid), "t": str(tenant_id), "e": event_type},
    )
    admin_session.commit()
    return eid


def _row(admin_session: Session, eid):
    admin_session.rollback()
    return admin_session.execute(
        text("SELECT status, attempts FROM outbox_events WHERE id = :i"),
        {"i": str(eid)},
    ).one()


def _record(tenant_id, scope: str, expires_at: datetime) -> IdempotencyRecord:
    return IdempotencyRecord(
        tenant_id=tenant_id,
        scope=scope,
        key=uuid.uuid4().hex,
        operation="probe",
        status="executed",
        result={},
        expires_at=expires_at,
    )


def test_delivers_counts_parked_events_and_purges_its_own_records(
    admin_session: Session, tenant_a, relay: Relay, cleanup
) -> None:
    past = datetime.now(UTC) - timedelta(days=1)
    future = datetime.now(UTC) + timedelta(days=1)
    expired = _record(tenant_a.id, "outbox:probe.echo", past)
    live = _record(tenant_a.id, "outbox:probe.echo", future)
    foreign = _record(tenant_a.id, "someone.else", past)
    admin_session.add_all([expired, live, foreign])
    admin_session.commit()
    ids = {expired.id, live.id, foreign.id}
    kept = {live.id, foreign.id}
    echo = _seed(admin_session, tenant_a.id, ECHO)
    orphan = _seed(admin_session, tenant_a.id, ORPHAN)

    def remaining() -> set:
        admin_session.rollback()
        return set(
            admin_session.scalars(
                select(IdempotencyRecord.id).where(IdempotencyRecord.id.in_(ids))
            )
        )

    def parked() -> bool:
        status = read_status(relay.status)
        return bool(status and (status["parked"] or {}).get(ORPHAN) == 1)

    process = relay.start()
    relay.wait_for(lambda: _row(admin_session, echo).status == "sent", process)
    relay.wait_for(parked, process)
    relay.wait_for(lambda: remaining() == kept, process)
    probe = subprocess.run(  # noqa: S603 - fixed argv
        relay.command("--probe"), cwd=ROOT, env=relay.env, check=False
    )
    assert probe.returncode == 0
    relay.stop(process)
    assert tuple(_row(admin_session, orphan)) == ("pending", 0)
    assert (relay.directory / f"echo-{echo}").read_text() == "x\n"


def test_housekeeping_counts_parked_events_and_purges_expired_records(
    admin_session: Session, tenant_a, relay: Relay, cleanup
) -> None:
    """The tenants come from `public.tenants`; nothing is configured for it."""
    expired = _record(
        tenant_a.id, "outbox:probe.echo", datetime.now(UTC) - timedelta(days=1)
    )
    admin_session.add(expired)
    admin_session.commit()
    expired_id = expired.id
    orphan = _seed(admin_session, tenant_a.id, ORPHAN)
    own = _seed(admin_session, tenant_a.id, OWN)

    def done() -> bool:
        status = read_status(relay.status)
        admin_session.rollback()
        gone = (
            admin_session.scalar(
                select(IdempotencyRecord.id).where(IdempotencyRecord.id == expired_id)
            )
            is None
        )
        return bool(status and (status["parked"] or {}).get(ORPHAN) == 1 and gone)

    process = relay.start()
    relay.wait_for(done, process)
    assert OWN not in read_status(relay.status)["parked"]
    relay.stop(process)
    for eid in (orphan, own):
        assert tuple(_row(admin_session, eid)) == ("pending", 0)


def test_a_handler_a_module_declares_is_run(
    admin_session: Session, tenant_a, relay: Relay, cleanup
) -> None:
    eid = _seed(admin_session, tenant_a.id, DECLARED)
    process = relay.start()
    relay.wait_for(lambda: _row(admin_session, eid).status == "sent", process)
    relay.stop(process)
    assert (relay.directory / f"declared-{eid}").read_text() == "x\n"


def test_a_handler_for_a_claimed_type_refuses_to_start(
    admin_session: Session, tenant_a, relay: Relay, cleanup
) -> None:
    eid = _seed(admin_session, tenant_a.id, ECHO)
    process = relay.start("claiming_assembly")
    assert process.wait(timeout=60) == 2, relay.log.read_text()
    assert f"{ECHO} (claimed by module relay_probe)" in relay.log.read_text()
    assert tuple(_row(admin_session, eid)) == ("pending", 0)


def test_sigterm_finishes_the_handler_in_hand_and_claims_no_more(
    admin_session: Session, tenant_a, relay: Relay, cleanup
) -> None:
    slow = _seed(admin_session, tenant_a.id, SLOW)
    process = relay.start()
    relay.wait_for((relay.directory / f"started-{slow}").exists, process)
    waiting = _seed(admin_session, tenant_a.id, ECHO)

    process.send_signal(signal.SIGTERM)
    time.sleep(1)
    assert process.poll() is None, "stopped before the handler finished"
    (relay.directory / "release").touch()
    assert process.wait(timeout=30) == 0, relay.log.read_text()

    assert (relay.directory / f"finished-{slow}").exists()
    assert _row(admin_session, slow).status == "sent"
    assert tuple(_row(admin_session, waiting)) == ("pending", 0)


def test_a_handler_that_kills_the_process_dies_at_the_limit(
    admin_session: Session, tenant_a, relay: Relay, cleanup
) -> None:
    eid = _seed(admin_session, tenant_a.id, CRASH)
    marker = relay.directory / f"crash-{eid}"

    def expire_lease() -> None:
        admin_session.execute(
            text(
                "UPDATE outbox_events SET leased_at = now() - interval '1 hour' "
                "WHERE id = :i"
            ),
            {"i": str(eid)},
        )
        admin_session.commit()

    for attempts in (0, 1, 2):
        process = relay.start()
        assert process.wait(timeout=60) == CRASH_EXIT, relay.log.read_text()
        assert tuple(_row(admin_session, eid)) == ("claimed", attempts)
        expire_lease()

    process = relay.start()
    relay.wait_for(lambda: _row(admin_session, eid).status == "dead", process)
    relay.stop(process)
    assert _row(admin_session, eid).attempts == 3
    assert marker.read_text() == "x\n" * 3


def test_a_delivered_event_keeps_its_attempt_count(
    admin_session: Session, tenant_a, relay: Relay, cleanup
) -> None:
    """One failed try stays visible on the delivered row."""
    eid = _seed(admin_session, tenant_a.id, ECHO)
    admin_session.execute(
        text("UPDATE outbox_events SET attempts = 2 WHERE id = :i"), {"i": str(eid)}
    )
    admin_session.commit()

    process = relay.start()
    relay.wait_for(lambda: _row(admin_session, eid).status == "sent", process)
    relay.stop(process)

    assert tuple(_row(admin_session, eid)) == ("sent", 2)


def test_an_unreadable_tenant_table_refuses_to_start(
    admin_session: Session, tenant_a, relay: Relay, cleanup
) -> None:
    eid = _seed(admin_session, tenant_a.id, ECHO)
    admin_session.execute(text("REVOKE SELECT ON public.tenants FROM app_user"))
    admin_session.commit()
    try:
        process = relay.start()
        assert process.wait(timeout=60) == 2, relay.log.read_text()
    finally:
        admin_session.rollback()
        admin_session.execute(text("GRANT SELECT ON public.tenants TO app_user"))
        admin_session.commit()
    assert "cannot read public.tenants" in relay.log.read_text()
    assert tuple(_row(admin_session, eid)) == ("pending", 0)
    assert not relay.status.exists()


def test_an_unstated_environment_refuses_to_start_without_an_app_key(
    relay: Relay,
) -> None:
    del relay.env["ENVIRONMENT"]
    relay.env.pop("DOTMAC_APP_NAME", None)
    process = relay.start()
    assert process.wait(timeout=60) == 2, relay.log.read_text()
    assert "set DOTMAC_APP_NAME" in relay.log.read_text()
    assert not relay.status.exists()
