"""`confirm-restore` and `detach-copy` have somebody to tell (D-1555).

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from dotmac_integration import restored
from dotmac_integration.models import TenantConnectorInstallation
from dotmac_kernel import app_keys
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.delivery_dispatch import redact_dispatches
from dotmac_kernel.delivery_models import CommunicationDispatch
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import restored as switches
from dotmac_money_flows.charging_switch import ChargingSwitch
from dotmac_money_flows.service_stops import ServiceStopMark
from dotmac_template_studio import notice_service
from sqlalchemy.orm import Session

from tests.past_the_orm import write_past_the_orm


def _database(schema: str, create: str, insert: str) -> sa.Connection:
    connection = sa.create_engine("sqlite://").connect()
    connection.execute(sa.text(f"ATTACH DATABASE ':memory:' AS {schema}"))
    connection.execute(sa.text(f"CREATE TABLE {schema}.{create}"))
    write_past_the_orm(connection, sa.text(f"INSERT INTO {schema}.{insert}"))
    return connection


def _sends() -> sa.Connection:
    connection = _database(
        "mod_intg",
        "tenant_delivery_attempts (state TEXT, terminal_at TEXT, leased_until "
        "TEXT, next_attempt_at TEXT, error_code TEXT, updated_at TEXT)",
        "tenant_delivery_attempts (state) VALUES ('pending'), ('retryable'), "
        "('in_flight'), ('delivered'), ('dead_letter')",
    )
    return connection


def _states(connection: sa.Connection, table: str) -> list[str]:
    rows = sa.table(table, sa.column("state"), schema="mod_intg")
    found = connection.execute(sa.select(rows.c.state))
    return sorted(row[0] for row in found)


def _restore() -> app_keys.Restore:
    """No moment known: every row is old."""
    return app_keys.Restore(None, frozenset())


def test_the_hooks_are_registered() -> None:
    assert restored.after_restore in app_keys._restore_hooks
    assert restored.after_copy in app_keys._detach_hooks
    assert switches.shut_switches in app_keys._restore_hooks
    assert switches.shut_switches in app_keys._detach_hooks


def test_after_a_restore_unfinished_sends_are_unknown() -> None:
    connection = _sends()
    assert restored.after_restore(connection, _restore()) == 3
    assert _states(connection, "tenant_delivery_attempts") == sorted(
        ["reconciliation_required"] * 3 + ["delivered", "dead_letter"]
    )


def _seed(connection: sa.Connection, table: sa.Table, **said: object) -> None:
    """One row written past the audit's guard: the state the restore finds."""
    values = dict(said)
    for column in table.columns:
        if column.name in values or column.nullable:
            continue
        kind = column.type.python_type
        default = getattr(column.default, "arg", None)
        if isinstance(default, str | int):
            values[column.name] = default
        elif kind is uuid.UUID:
            values[column.name] = uuid.uuid4().hex
        elif kind is datetime:
            values[column.name] = "2027-01-01 00:00:00"
        elif kind in (dict, list):
            values[column.name] = "{}" if kind is dict else "[]"
        elif kind in (int, bool):
            values[column.name] = 0
        elif column.server_default is None:
            values[column.name] = "x"
    names = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    connection.connection.dbapi_connection.execute(
        f"INSERT INTO {table.fullname} ({names}) VALUES ({marks})",
        tuple(values.values()),
    )


def _recorded(model: type) -> sa.Connection:
    connection = sa.create_engine("sqlite://").connect()
    table = model.__table__
    connection.exec_driver_sql(f"ATTACH DATABASE ':memory:' AS {table.schema}")
    table.create(connection)
    AuditEvent.__table__.create(connection)
    return connection


def _lines(connection: sa.Connection) -> list[tuple[str, str]]:
    table = AuditEvent.__table__
    found = connection.execute(sa.select(table.c.action, table.c.actor_id))
    return [tuple(row) for row in found]


def test_a_copys_connections_are_off_by_a_recorded_change() -> None:
    model = TenantConnectorInstallation
    connection = _recorded(model)
    for state in ("enabled", "quarantined"):
        _seed(connection, model.__table__, state=state)
    assert restored.after_copy(connection) == 1
    assert _states(connection, "tenant_connector_installations") == [
        "disabled",
        "quarantined",
    ]
    assert _lines(connection) == [("record.changed", "app-keys")]


def test_network_orders_that_are_not_over_are_unknown() -> None:
    connection = _database(
        "mod_intg",
        "tenant_provision_operations (state TEXT, finished_at TEXT, leased_until "
        "TEXT, next_attempt_at TEXT, error_code TEXT, updated_at TEXT)",
        "tenant_provision_operations (state) VALUES ('planned'), ('applying'), "
        "('succeeded')",
    )
    assert restored.after_restore(connection, _restore()) == 2
    assert _states(connection, "tenant_provision_operations") == [
        "reconciliation_required",
        "reconciliation_required",
        "succeeded",
    ]


def test_waiting_mail_is_for_a_person(monkeypatch: pytest.MonkeyPatch) -> None:
    """On the real table: an ended message has its end time, so it is erased."""
    written: list[dict] = []
    monkeypatch.setattr(
        app_keys, "write_audit_event", lambda db, **said: written.append(said)
    )
    monkeypatch.setattr(app_keys, "app_name", lambda: "app")
    tenant = uuid.uuid4()
    connection = sa.create_engine("sqlite://").connect()
    CommunicationDispatch.__table__.create(connection)
    rows = {
        "waiting": {},
        "secret": {"secret_until": datetime(2030, 1, 1, tzinfo=UTC)},
        "sent": {"status": "sent", "terminal_at": datetime(2027, 1, 1, tzinfo=UTC)},
    }
    with Session(bind=connection) as db:
        for name, more in rows.items():
            db.add(
                CommunicationDispatch(
                    dispatch_id=uuid.uuid4(),
                    tenant_id=tenant,
                    idempotency_key=name,
                    channel="email",
                    category="c",
                    address="a@example.test",
                    text_body="hello",
                    content_fingerprint="f",
                    template_provenance="legacy:t",
                    **more,
                )
            )
        db.flush()
    assert app_keys._end_waiting_mail(connection, "database restored") == 2
    assert [one["action"] for one in written] == [
        "communication.dispatch.outcome_unknown"
    ] * 2
    with Session(bind=connection) as db:

        def read() -> dict[str, CommunicationDispatch]:
            found = db.scalars(
                sa.select(CommunicationDispatch).execution_options(
                    populate_existing=True
                )
            )
            return {row.idempotency_key: row for row in found}

        found = read()
        assert {found[name].status for name in ("waiting", "secret")} == {"dead"}
        assert found["waiting"].terminal_at and found["secret"].terminal_at
        assert found["secret"].address is None
        assert found["waiting"].address == "a@example.test"
        assert found["sent"].status == "sent"
        later = datetime.now(UTC) + timedelta(days=1)
        redact_dispatches(db, tenant, before=later)
        assert read()["waiting"].address is None


def test_a_warning_waiting_in_the_backup_counts_from_the_restore(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Made 19 days ago, ended by the restore today: nobody is stopped on the
    first run, the 14 days of "nobody reached" begin now."""
    monkeypatch.setattr(app_keys, "write_audit_event", lambda db, **said: None)
    monkeypatch.setattr(app_keys, "app_name", lambda: "app")
    tenant, dispatch = uuid.uuid4(), uuid.uuid4()
    now = datetime.now(UTC)
    made = now - timedelta(days=19)
    connection = sa.create_engine("sqlite://").connect()
    CommunicationDispatch.__table__.create(connection)
    with Session(bind=connection) as db:
        db.add(
            CommunicationDispatch(
                dispatch_id=dispatch,
                tenant_id=tenant,
                idempotency_key="k",
                channel="email",
                category="c",
                address="a@example.test",
                text_body="hello",
                content_fingerprint="f",
                template_provenance="legacy:t",
                created_at=made,
            )
        )
        db.flush()
    assert app_keys._end_waiting_mail(connection, "database restored") == 1
    message = SimpleNamespace(
        dedupe_key="k",
        status="queued",
        reason=None,
        dispatch_id=dispatch,
        created_at=made,
    )
    monkeypatch.setattr(
        notice_service,
        "message_state",
        stand_in(notice_service.message_state, lambda *a: "failed"),
    )
    with Session(bind=connection) as db:
        reader = SimpleNamespace(
            scalars=lambda query: SimpleNamespace(all=lambda: [message]),
            scalar=db.scalar,
        )
        first = notice_service.message_unreached_since(reader, tenant, "code", "k")
    assert first is not None and first + timedelta(days=14) > now


def test_a_switch_that_is_on_needs_a_new_press() -> None:
    connection = _recorded(ChargingSwitch)
    for status, mark in (("on", "c:1:2"), ("on", "test:c:1:2"), ("off", "c:1:2")):
        _seed(connection, ChargingSwitch.__table__, status=status, database_mark=mark)
    assert switches.shut_switches(connection) == 2
    found = connection.execute(
        sa.text("SELECT status, database_mark FROM mod_mflows.charging_switches")
    ).all()
    assert sorted(found, key=str) == sorted(
        [("on", None), ("on", "test:"), ("off", "c:1:2")], key=str
    )
    assert _lines(connection) == [("record.changed", "app-keys")] * 2


def test_after_a_restore_only_a_stop_not_sent_is_given_anew() -> None:
    assert switches.give_notices_anew in app_keys._restore_hooks
    assert switches.give_notices_anew not in app_keys._detach_hooks
    connection = _recorded(ServiceStopMark)
    for ref, told in (("waiting", False), ("told", True)):
        _seed(
            connection,
            ServiceStopMark.__table__,
            service_ref=ref,
            told=told,
            seen_at="2027-01-10 00:00:00",
        )
    assert switches.give_notices_anew(connection, _restore()) == 1
    found = connection.execute(
        sa.text("SELECT service_ref, seen_at FROM mod_mflows.service_stop_marks")
    ).all()
    assert {ref: seen is None for ref, seen in found} == {
        "waiting": True,
        "told": False,
    }
