"""A device's first call to the management server: taken in only when its whole
serial is a recorded device's, and nothing is read until a server is named.
Made-up serials. Not run."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.models import Base, Tenant
from dotmac_network_control import call_ins, desired, settings, tasks
from dotmac_network_control.models import (
    DEVICE_MODELS,
    AcsCallIn,
    DeviceAccess,
    DeviceChange,
)
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from tests.unit.test_device_changes import held, nobody_holds_back

__all__ = ["held", "nobody_holds_back"]


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_netctrl": None}},
    )
    Base.metadata.create_all(
        engine,
        tables=[
            Tenant.__table__,
            *(m.__table__ for m in (*DEVICE_MODELS, AcsCallIn)),
        ],
    )
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


@pytest.fixture
def server(monkeypatch):
    """Whether the management server lets in only our own devices."""
    said = {"closed": False}
    monkeypatch.setattr(call_ins, "resolve_value", lambda *a, **k: said["closed"])
    return said


def _called(serial, ref="acs-1"):
    return {
        "device": ref,
        "serial_number": serial,
        "manufacturer": "maker",
        "product_class": "model",
        "registered": "2030-01-01T00:00:00+00:00",
    }


def _recorded(db, tenant, serial):
    access = desired._unreached(db, tenant, serial)
    db.flush()
    return access


def _state(db):
    return db.scalars(select(AcsCallIn.state)).one()


@pytest.mark.parametrize("said", ["MADE00001234", "made00001234"])
def test_a_closed_server_s_recorded_serial_is_taken_in(db, held, server, said):
    server["closed"] = True
    tenant = uuid4()
    access = _recorded(db, tenant, "MADE00001234")
    assert call_ins.keep(db, tenant, "acs", [_called(said)]) == 1
    assert _state(db) == "taken_in"
    assert (access.device_type, access.connection, access.remote_ref) == (
        "acs",
        "acs",
        "acs-1",
    )
    assert db.scalars(select(DeviceChange)).all() == []


@pytest.mark.parametrize(
    "said", ["MADE0000123", "00001234", "XMADE00001234", "MADE00001235"]
)
def test_a_part_of_a_serial_takes_nothing_in(db, held, server, said):
    server["closed"] = True
    tenant = uuid4()
    access = _recorded(db, tenant, "MADE00001234")
    call_ins.keep(db, tenant, "acs", [_called(said)])
    assert _state(db) == "unknown"
    assert access.remote_ref is None


def test_an_unknown_one_is_only_listed_until_it_is_recorded(db, held, server):
    server["closed"] = True
    tenant = uuid4()
    call_ins.keep(db, tenant, "acs", [_called("MADE00001234")])
    assert _state(db) == "unknown"
    assert db.scalars(select(DeviceAccess)).all() == []
    _recorded(db, tenant, "MADE00001234")
    assert call_ins.keep(db, tenant, "acs", [_called("MADE00001234")]) == 0
    assert _state(db) == "taken_in"


def test_a_serial_alone_waits_for_a_person(db, held, server):
    assert settings.CALL_IN_SERVER_CLOSED.default is False
    tenant = uuid4()
    access = _recorded(db, tenant, "MADE00001234")
    call_ins.keep(db, tenant, "acs", [_called("MADE00001234")])
    assert (_state(db), access.remote_ref) == ("waiting", None)
    one = db.scalars(select(AcsCallIn.id)).one()
    assert call_ins.take_in(db, tenant, one)
    assert (_state(db), access.remote_ref) == ("taken_in", "acs-1")
    assert not call_ins.take_in(db, tenant, one)


def test_nothing_is_read_until_a_server_is_named(db, held, monkeypatch):
    assert settings.CALL_IN_CONNECTION.default == ""

    class Carrier:
        def read(self, *args: object) -> None:
            raise AssertionError("a server was asked")

    class Sessions:
        @contextmanager
        def transaction(self):
            yield db

    monkeypatch.setattr(tasks, "carrier", lambda: Carrier())
    monkeypatch.setattr(call_ins, "resolve_value", lambda *a, **k: "")
    outcome = call_ins.read_call_ins(
        Sessions(), None, SimpleNamespace(tenant_id=uuid4())
    )
    assert outcome.detail == "off"
