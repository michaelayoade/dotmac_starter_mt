"""A customer's own Wi-Fi and home network (J26, D-1430, D-1431).

Written from the rules: two switches off, nothing kept that can't go now, one
open change, so many a day, never sent for another holder.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.contributions import ContributionRegistry, install_contributions
from dotmac_kernel.models import Base, Tenant
from dotmac_network_control import desired, own_values, sending, settings
from dotmac_network_control.manifest import module as network_module
from dotmac_network_control.models import (
    DEVICE_MODELS,
    DeviceAccess,
    DeviceSecret,
    SendPolicy,
)
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

NOW = datetime(2030, 1, 1, tzinfo=UTC)
NAME, KEY = "Example.SSID", "Example.KeyPassphrase"


@pytest.fixture(autouse=True)
def nobody_holds_back():
    install_contributions(ContributionRegistry([network_module]))


@pytest.fixture
def said(monkeypatch):
    from cryptography.fernet import Fernet

    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    held = {spec.key: spec.default for spec in settings.SPECS}
    held["wifi_name_parameters"] = NAME
    held["wifi_key_parameters"] = KEY
    held["customer_wifi_change"] = True
    for module in (desired, sending):
        monkeypatch.setattr(module, "_setting", lambda db, tenant, spec: held[spec.key])
    monkeypatch.setattr(
        own_values, "company_day", lambda db, tenant, moment: date(2030, 1, 1)
    )
    return held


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
            *(m.__table__ for m in (*DEVICE_MODELS, SendPolicy)),
        ],
    )
    with Session(engine, expire_on_commit=False) as session:
        yield session


def device(db, tenant, *, sending_on=True):
    """A home device recorded as one customer's."""
    if sending_on:
        found = sending.policy_made(db, tenant, "acs")
        found.mode = "all"
    access_id = desired.attach(
        db,
        tenant_id=tenant,
        device_ref="SERIAL0001",
        device_type="acs",
        connection="acs",
        remote_ref="example-device",
    )
    db.get(DeviceAccess, access_id).account_id = uuid4()
    db.flush()
    return access_id


def save(db, tenant, access_id, field="wifi_name", value="home", now=NOW):
    return own_values.save(
        db,
        tenant_id=tenant,
        access_id=access_id,
        field=field,
        value=value,
        now=now,
    )


def held(db):
    return db.scalars(select(DeviceSecret)).all()


def taken(db):
    """As after the device took what was sent."""
    for row in held(db):
        row.sent = desired.mark_of(row)
        row.taken_at = NOW
    db.flush()


def test_switched_off_it_is_not_offered_and_nothing_is_kept(db, said):
    tenant = uuid4()
    access = device(db, tenant)
    said["customer_wifi_change"] = False
    assert not own_values.offered(db, tenant, access, "wifi_name")
    with pytest.raises(desired.DeviceError):
        save(db, tenant, access)
    assert held(db) == []


def test_the_second_switch_is_its_own(db, said):
    tenant = uuid4()
    access = device(db, tenant)
    assert own_values.offered(db, tenant, access, "wifi_key")
    assert not own_values.offered(db, tenant, access, "lan_dns")


def test_while_nothing_can_be_sent_nothing_is_kept(db, said):
    tenant = uuid4()
    access = device(db, tenant, sending_on=False)
    assert own_values.closed(db, tenant, access, "wifi_name") == own_values.NOT_NOW
    with pytest.raises(desired.DeviceError):
        save(db, tenant, access)
    assert held(db) == []


def test_a_value_kept_from_before_is_not_sent_by_switching_on(db, said):
    tenant = uuid4()
    access = device(db, tenant)
    save(db, tenant, access)
    for row in held(db):
        row.held_why = desired.KEPT  # as step nc_0021 leaves it
    db.flush()
    assert desired._want_secrets(db, tenant, NOW) == set()
    assert "Not sent. Save it again to send it." in own_values.said(
        db, tenant, access, "wifi_name"
    )
    assert save(db, tenant, access)  # the same value, pressed again
    assert all(row.held_why is None for row in held(db))


def test_the_same_value_again_does_nothing_and_counts_nothing(db, said):
    tenant = uuid4()
    access = device(db, tenant)
    assert save(db, tenant, access)
    assert not save(db, tenant, access)
    assert db.get(DeviceAccess, access).own_count == 1


def test_the_fourth_change_of_a_day_is_refused(db, said):
    tenant = uuid4()
    access = device(db, tenant)
    for number in range(3):
        assert save(db, tenant, access, value=f"home-{number}")
    with pytest.raises(desired.DeviceError):
        save(db, tenant, access, value="home-4")


@pytest.mark.parametrize("key", ["a" * 7, "a" * 64])
def test_a_password_of_7_or_64_is_refused_without_repeating_it(db, said, key):
    tenant = uuid4()
    access = device(db, tenant)
    with pytest.raises(desired.DeviceError) as refused:
        save(db, tenant, access, "wifi_key", key)
    assert key not in str(refused.value)
    assert held(db) == []


def test_a_password_is_never_said(db, said):
    tenant = uuid4()
    access = device(db, tenant)
    save(db, tenant, access, "wifi_key", "example-key-1234")
    taken(db)
    lines = own_values.said(db, tenant, access, "wifi_key")
    assert lines == ["On your device since 2030-01-01."]
    column = own_values.state_column(db, _Scope(tenant), [access], None)
    assert column == {access: "Wi-Fi password: on the device"}


class _Scope:
    def __init__(self, tenant_id):
        self.tenant_id = tenant_id


def test_a_device_with_another_holder_is_not_sent_the_value(db, said):
    tenant = uuid4()
    access = device(db, tenant)
    save(db, tenant, access)
    db.get(DeviceAccess, access).account_id = uuid4()
    db.flush()
    assert desired._want_secrets(db, tenant, NOW + timedelta(minutes=1)) == set()
    assert [row.held_why for row in held(db)] == [desired.HOLDER]


def test_a_colleagues_change_is_not_marked_as_the_customers(db, said):
    tenant = uuid4()
    access = device(db, tenant)
    desired.customer_wifi(
        db,
        tenant_id=tenant,
        access_id=access,
        name="set-by-staff",
        key=None,
        now=NOW,
        own=False,
    )
    assert [row.customer_mark for row in held(db)] == [None]


def test_the_next_holder_is_not_told_what_the_one_before_gave(db, said):
    tenant = uuid4()
    access = device(db, tenant)
    save(db, tenant, access, value="of-the-first")
    taken(db)
    db.get(DeviceAccess, access).account_id = uuid4()
    db.flush()
    assert own_values.said(db, tenant, access, "wifi_name") == ["Not set here"]
    assert (
        own_values.own_secret("wifi_name").is_set(
            SimpleNamespace(db=db, tenant_id=tenant), access
        )
        is False
    )
    assert save(db, tenant, access, value="of-the-first")  # theirs now
