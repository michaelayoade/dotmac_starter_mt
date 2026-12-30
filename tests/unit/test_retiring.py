"""Retired by a day: kept, refused while in use, not offered for a new choice."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.web_surfaces import STAFF
from dotmac_network_access import settings
from dotmac_network_access.contracts import RegisterNasAttachment
from dotmac_network_access.models import AccessSession, NasAttachment
from dotmac_network_access.pages import NAS
from dotmac_network_access.retire import RETIRE_NAS
from dotmac_network_access.service import AccessConflict, register_nas_attachment
from dotmac_network_control.definitions import (
    DEVICE_PRESET,
    OLT_PROFILE,
    _wish_from_profile,
)
from dotmac_network_control.models import DevicePreset, OltProfile
from dotmac_network_control.retire import RETIRE_OLT_PROFILE, RETIRE_PRESET
from dotmac_network_topology.definitions import PATH
from dotmac_network_topology.models import PathProjection
from dotmac_network_topology.retire import RETIRE_PATH
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

NOW = datetime(2026, 3, 14, 9, 0, tzinfo=UTC)
TODAY = NOW.date()
TENANT = uuid4()


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {
                "mod_netctrl": None,
                "mod_netaccess": None,
                "mod_nettop": None,
            }
        },
    )
    Base.metadata.create_all(
        engine,
        tables=[
            Tenant.__table__,
            *(
                model.__table__
                for model in (
                    OltProfile,
                    DevicePreset,
                    NasAttachment,
                    AccessSession,
                    PathProjection,
                )
            ),
        ],
    )
    with Session(engine, expire_on_commit=False) as session:
        yield session


def ctx(db):
    return ListContext(db, TENANT, None, str(uuid4()), NOW, audience=STAFF)


def profile(db):
    row = OltProfile(
        tenant_id=TENANT,
        name="made up",
        line_profile=10,
        service_profile=20,
        vlan=100,
        user_vlan=100,
        traffic_profile=7,
    )
    db.add(row)
    db.flush()
    return row


def preset(db, state):
    row = DevicePreset(
        tenant_id=TENANT,
        name="made up",
        connection="acs",
        parameters="{}",
        state=state,
    )
    db.add(row)
    db.flush()
    return row


def retire(db, action, row, on=TODAY):
    action.run(ctx(db), row.id, {"on": on})


def refused(db, action, row, code, on=TODAY):
    with pytest.raises(ActionRefused) as said:
        retire(db, action, row, on)
    assert said.value.reason.endswith(code)


def test_the_day_is_put_on_it_once_and_it_stays(db):
    row = profile(db)
    retire(db, RETIRE_OLT_PROFILE, row)
    assert db.get(OltProfile, row.id).retired_on == TODAY
    refused(db, RETIRE_OLT_PROFILE, row, "refused.retired")


def test_a_day_that_has_not_come_is_refused(db):
    row = profile(db)
    tomorrow = TODAY + timedelta(days=1)
    refused(db, RETIRE_OLT_PROFILE, row, "refused.retire_day", tomorrow)
    assert row.retired_on is None


def test_nothing_is_wished_from_a_retired_profile_set(db):
    row = profile(db)
    retire(db, RETIRE_OLT_PROFILE, row)
    with pytest.raises(ActionRefused):
        _wish_from_profile(
            ctx(db),
            uuid4(),
            {"profile": str(row.id), "port": "0/1/2", "number": "5", "serial": "S1"},
        )


@pytest.mark.parametrize("state", ["finding", "applying"])
def test_a_preset_at_work_is_not_retired(db, state):
    row = preset(db, state)
    refused(db, RETIRE_PRESET, row, "refused.preset_busy")
    assert row.retired_on is None


def session_on(db, state):
    db.add(
        AccessSession(
            tenant_id=TENANT,
            subject_ref="made-up",
            nas_ref="192.0.2.1",
            session_ref="s1",
            state=state,
            started_at=NOW,
            last_seen_at=NOW,
            input_octets=0,
            output_octets=0,
        )
    )
    db.flush()


NAS_SAID = RegisterNasAttachment("192.0.2.1", "server", "radius", "made-up")


def test_a_nas_with_a_running_session_is_not_retired(db, monkeypatch):
    monkeypatch.setattr(settings, "same_start_seconds", lambda *a: 120)
    nas_id = register_nas_attachment(db, tenant_id=TENANT, command=NAS_SAID)
    session_on(db, "active")
    refused(db, RETIRE_NAS, db.get(NasAttachment, nas_id), "refused.nas_sessions")


def test_a_retired_nas_is_in_use_again_when_recorded_again(db):
    nas_id = register_nas_attachment(db, tenant_id=TENANT, command=NAS_SAID)
    with pytest.raises(AccessConflict):
        register_nas_attachment(db, tenant_id=TENANT, command=NAS_SAID)
    retire(db, RETIRE_NAS, db.get(NasAttachment, nas_id))
    assert register_nas_attachment(db, tenant_id=TENANT, command=NAS_SAID) == nas_id
    assert db.get(NasAttachment, nas_id).retired_on is None


def test_a_path_is_retired_and_stays(db):
    row = PathProjection(
        tenant_id=TENANT,
        source_ref="a",
        destination_ref="b",
        hop_refs=[],
        link_ids=[],
        total_cost=0,
        reachable=False,
        as_of=NOW,
        rebuilt_at=NOW,
    )
    db.add(row)
    db.flush()
    retire(db, RETIRE_PATH, row, date(2026, 3, 1))
    assert db.get(PathProjection, row.id).retired_on == date(2026, 3, 1)


@pytest.mark.parametrize("kind", [OLT_PROFILE, DEVICE_PRESET, NAS, PATH])
def test_a_retired_one_is_not_offered_for_a_new_choice(kind):
    # the day field says ``ends=True``: every record box asks with this condition
    assert "retired_on IS NULL" in str(kind.data.reader.offered)
