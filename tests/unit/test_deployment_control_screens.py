"""What the app hands in, the server being added, and the agent's front door.

In-memory SQLite, logic only. The screens themselves are exercised on the local
control plane.
"""

from __future__ import annotations

import base64
import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_deployment_control import (
    DeployHost,
    DeploymentControlError,
    RegisterServerCommand,
    SecondStepRequiredError,
    agent,
    enrolment,
    host,
    install_deploy_host,
    module,
    practice_only,
    register_server,
)
from dotmac_deployment_control.host import deploy_host
from dotmac_deployment_control.models import ServerEnrolment
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.models import Base
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from tests.record_app_key import record_app_key

KEY = base64.b64encode(b"k" * 32).decode()
KERNEL_TABLES = {
    "platform_idempotency_records",
    "platform_audit_events",
    "platform_admins",
    "platform_outbox_events",
}


@pytest.fixture(autouse=True)
def _nothing_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test installs its own host; what was there comes back after it."""
    monkeypatch.setattr(host, "_host", DeployHost())
    monkeypatch.setattr(host, "_installed", False)


@pytest.fixture
def db() -> Generator[Session, None, None]:
    install_audit_actions(AuditActionRegistry.from_manifests([module]))
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def _attach(connection, _record):  # type: ignore[no-untyped-def]
        connection.isolation_level = None
        connection.execute("ATTACH DATABASE ':memory:' AS mod_deploy")

    @event.listens_for(engine, "begin")
    def _begin(connection):  # type: ignore[no-untyped-def]
        connection.exec_driver_sql("BEGIN")

    Base.metadata.create_all(
        engine,
        tables=[
            table
            for table in Base.metadata.tables.values()
            if table.schema == "mod_deploy" or table.name in KERNEL_TABLES
        ],
    )
    record_app_key(engine)
    with Session(engine, autoflush=False) as session:
        yield session
    engine.dispose()


def _server(db: Session) -> uuid.UUID:
    return register_server(
        db,
        RegisterServerCommand(
            uuid.uuid4().hex, "practice-1", actor_ref="a", second_step_done=True
        ),
    ).id


def test_with_nothing_installed_everything_refuses(db: Session) -> None:
    host = deploy_host()
    with pytest.raises(SecondStepRequiredError):
        host.second_step()
    assert host.order_public is None and host.proves is None and host.releases is None
    assert not agent._through_door({agent.DOOR_HEADER: ""})
    assert agent._enrol(db, {"code": "x", "public_key": KEY}) == (503, {})


@pytest.mark.parametrize(
    ("environments", "names"),
    [
        (["production"], ["demo"]),
        (["staging"], ["demo"]),
        (["practice"], ["demo-live"]),
        (["practice"], ["PROD-db"]),
        (["practice", "live"], []),
        ([], ["erp-production"]),
    ],
)
def test_practice_only_refuses_everything_else(environments, names) -> None:
    check = practice_only(["practice", "live"])
    assert check(environments=["practice"], names=["demo-1"])
    with pytest.raises(SecondStepRequiredError):
        check(environments=environments, names=names)


def test_a_code_works_once_and_a_person_compares_the_whole_key(db: Session) -> None:
    server_id = _server(db)
    code = enrolment.issue_code(db, server_id)
    assert enrolment.present_key(db, code, KEY) == server_id
    with pytest.raises(DeploymentControlError):
        enrolment.present_key(db, code, KEY)
    printed = enrolment.fingerprint(b"k" * 32)
    for wrong in ("", printed[:-1], "sha256:" + "0" * 64):
        with pytest.raises(DeploymentControlError):
            enrolment.compared_key(db, server_id, wrong)
    assert enrolment.compared_key(db, server_id, printed) == KEY


def test_an_old_code_and_a_short_key_are_refused(db: Session) -> None:
    server_id = _server(db)
    code = enrolment.issue_code(db, server_id)
    with pytest.raises(ValueError):
        enrolment.present_key(db, code, base64.b64encode(b"short").decode())
    row = db.get(ServerEnrolment, server_id)
    assert row is not None
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db.flush()
    with pytest.raises(DeploymentControlError):
        enrolment.present_key(db, code, KEY)


@pytest.mark.parametrize(
    ("configured", "said", "through"),
    [("s3cret", "s3cret", True), ("s3cret", "other", False), ("", "", False)],
)
def test_the_agent_routes_need_the_front_door(
    configured: str, said: str, through: bool
) -> None:
    install_deploy_host(DeployHost(agent_door_secret=configured))
    assert agent._through_door({agent.DOOR_HEADER: said}) is through
