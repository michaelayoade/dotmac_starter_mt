"""The fields an organisation makes, and the lists their choices come from."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from dotmac_kernel.lists import FieldErrors
from dotmac_kernel.record_own_fields import takes_own_fields
from dotmac_records import own_fields as own
from dotmac_records.models import PickList, PickValue, RecordField, RecordFieldValue
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT, ACTOR, RECORD = uuid.uuid4(), str(uuid.uuid4()), uuid.uuid4()
KIND = "ticketing.ticket"


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    monkeypatch.setattr(own, "write_audit_event", lambda db, **k: None)
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_records": None}},
    )
    for model in (PickList, PickValue, RecordField, RecordFieldValue):
        model.__table__.create(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def _field(db: Session, label: str, kind: str, **more: object) -> RecordField:
    return own.add_field(
        db,
        tenant_id=TENANT,
        actor_id=ACTOR,
        record_type=KIND,
        label=label,
        kind=kind,
        outside=frozenset({"customer"}),
        used_names=frozenset({"number"}),
        panels=frozenset({"details"}),
        **more,  # type: ignore[arg-type]
    )


def test_a_choice_keeps_the_id_through_rename_and_merge(db: Session) -> None:
    who = {"tenant_id": TENANT, "actor_id": ACTOR}
    listed = own.add_list(db, name="Ticket type", **who)
    fault = own.add_value(db, list_id=listed.id, name="Fault", **who)
    broken = own.add_value(db, list_id=listed.id, name="Broken", **who)
    field = _field(db, "Type", "choice", list_id=listed.id, required=True)
    assert field.name == "own_type" and field.audiences == ""
    ctx = SimpleNamespace(
        db=db, tenant_id=TENANT, actor_id=ACTOR, now=datetime.now(UTC)
    )
    with pytest.raises(FieldErrors):  # must be filled on a new record
        own._save(ctx, KIND, RECORD, {}, True)
    with pytest.raises(FieldErrors):  # an unknown value is never added
        own._save(ctx, KIND, RECORD, {"own_type": "Outage"}, True)
    assert own._save(ctx, KIND, RECORD, {"own_type": "broken"}, True)
    own.rename_value(db, value_id=broken.id, name="Damaged", **who)
    assert own._read(ctx, KIND, RECORD) == {"own_type": str(broken.id)}
    own.merge_value(db, value_id=broken.id, into=fault.id, **who)
    assert own._read(ctx, KIND, RECORD) == {"own_type": str(fault.id)}
    with pytest.raises(own.OwnFieldRefused):
        own.delete_value(db, value_id=broken.id, **who)
    own.merge_value(db, value_id=broken.id, into=None, **who)
    assert own._read(ctx, KIND, RECORD) == {"own_type": str(broken.id)}


def test_a_sensitive_name_is_private_and_outsiders_are_marked(db: Session) -> None:
    with pytest.raises(own.OwnFieldRefused):
        _field(db, "Salary", "number")
    with pytest.raises(own.OwnFieldRefused):
        _field(db, "Note for them", "text", audiences=("reseller",))
    with pytest.raises(own.OwnFieldRefused):  # the record says that already
        _field(db, "Number", "text")
    with pytest.raises(own.OwnFieldRefused):
        _field(db, "Extra", "text", section="Details")


def test_money_rows_and_staff_pay_take_none() -> None:
    def model(**said: object) -> object:
        kind = SimpleNamespace(code="thing", parent="", extends=None, staff_money=False)
        kind.__dict__.update(said)
        return SimpleNamespace(__kind__=kind, __table__=SimpleNamespace(name="things"))

    assert not takes_own_fields(model(staff_money=True))
    assert not takes_own_fields(model(parent="order"))


def test_a_payment_takes_none() -> None:
    from dotmac_sales.billed import OrderPayment

    assert not takes_own_fields(OrderPayment)


def test_a_dependent_list_stores_the_choice_and_shows_its_group(db: Session) -> None:
    who = {"tenant_id": TENANT, "actor_id": ACTOR}
    region = own.add_list(db, name="Region", **who)
    north = own.add_value(db, list_id=region.id, name="North", **who)
    area = own.add_list(db, name="Area", parent_id=region.id, **who)
    with pytest.raises(own.OwnFieldRefused):  # every value belongs to one
        own.add_value(db, list_id=area.id, name="Hill", **who)
    hill = own.add_value(db, list_id=area.id, name="Hill", parent_value=north.id, **who)
    with pytest.raises(own.OwnFieldRefused):  # one level
        own.add_list(db, name="Street", parent_id=area.id, **who)
    _field(db, "Area", "choice", list_id=area.id)
    ctx = SimpleNamespace(db=db, tenant_id=TENANT)
    (made,) = own._fields(ctx, KIND)
    assert made.shown(str(hill.id)) == (("Region", "North"), ("Area", "Hill"))
    with pytest.raises(own.OwnFieldRefused):
        own.delete_value(db, value_id=north.id, **who)
