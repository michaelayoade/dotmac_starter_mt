"""Numbers, escalations, questionnaires and switching off, from declarations."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_durable_timers import admin
from dotmac_forms.contracts import FieldType
from dotmac_forms.definitions import (
    Question,
    Questionnaire,
    Section,
    declare_questionnaire,
    ensure_questionnaire,
)
from dotmac_forms.models import TENANT_MODELS
from dotmac_forms.web import answer_of
from dotmac_kernel import record_follow_ups, record_numbers
from dotmac_kernel.commands import Key
from dotmac_kernel.datasets import Use
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.planes import ModulePlane
from dotmac_operational_escalations import definitions as escalations
from sqlalchemy import Column, MetaData, Table, create_engine
from sqlalchemy.orm import Session
from starlette.datastructures import FormData


def test_a_number_is_never_typed_and_one_series_has_one_format() -> None:
    record_numbers.numbered("Number", series="probe.one", prefix="A")
    record_numbers.numbered("Number", series="probe.one", prefix="A")
    with pytest.raises(ValueError):
        record_numbers.numbered("Number", series="probe.one", prefix="B")
    with pytest.raises(ValueError):
        record_numbers.numbered("Number", series="probe.two", uses=Use.CREATE)


def test_a_numbered_record_is_refused_when_nothing_gives_numbers(monkeypatch) -> None:
    made = record_numbers.numbered("Number", series="probe.three")
    table = Table("probe_numbered", MetaData(), Column("id", made.column.type))
    column = made.column._copy()
    column.name = column.key = "number"
    table.append_column(column)
    monkeypatch.setattr(record_numbers, "_giver", [])
    with pytest.raises(RuntimeError):
        record_numbers.give_numbers(None, uuid4(), table, uuid4())
    monkeypatch.setattr(record_numbers, "_giver", [lambda *a: "A-1"])
    assert record_numbers.give_numbers(None, uuid4(), table, uuid4()) == {
        "number": "A-1"
    }


def test_a_job_that_may_not_be_switched_off_is_refused_before_the_database() -> None:
    entry = SimpleNamespace(
        spec=SimpleNamespace(plane=ModulePlane.TENANT, switchable=False)
    )
    with pytest.raises(ConflictError):
        admin.pause(None, tenant_id=uuid4(), entry=entry, now=None, actor="a")


def test_the_declared_actions_raise_and_settle(monkeypatch) -> None:
    said: list[tuple[str, str]] = []
    monkeypatch.setattr(
        escalations,
        "raise_for_event",
        lambda db, scope, event: said.append(("raise", event.trigger)),
    )
    monkeypatch.setattr(
        escalations,
        "cancel_for_subject",
        lambda db, scope, **kw: said.append(("settle", kw["reason"])),
    )
    actions = [SimpleNamespace(code=c) for c in ("submit", "approve")]
    model = type(
        "Order",
        (),
        {
            "__kind__": SimpleNamespace(
                code="probe_order", lifecycle=SimpleNamespace(actions=actions)
            )
        },
    )
    with pytest.raises(ValueError):
        escalations.escalates(model, raised_by=("send",))
    escalations.escalates(model, raised_by=("submit",), settled_by=("approve",))
    ctx = SimpleNamespace(db=None, tenant_id=uuid4(), now=datetime.now(UTC))
    for action in ("submit", "approve"):
        escalations.follow_escalations(ctx, model, action, uuid4(), Key("form", "k"))
    assert said == [("raise", "submit"), ("settle", "approve")]


def test_a_declared_questionnaire_is_published_once() -> None:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_forms": None}},
    )
    Base.metadata.create_all(
        engine, tables=[Tenant.__table__, *(m.__table__ for m in TENANT_MODELS)]
    )
    declare_questionnaire(
        Questionnaire(
            "probe_visit",
            "Visit",
            (Section("visit", "Visit", (Question("note", "Note"),)),),
        )
    )
    with Session(engine) as db:
        row = Tenant(slug="probe", name="Probe")
        db.add(row)
        db.flush()
        now = datetime.now(UTC)
        first = ensure_questionnaire(db, tenant_id=row.id, code="probe_visit", now=now)
        again = ensure_questionnaire(db, tenant_id=row.id, code="probe_visit", now=now)
        assert first == again


def test_what_follows_an_action_never_stops_it(monkeypatch) -> None:
    written: list[dict] = []
    monkeypatch.setattr(
        record_follow_ups,
        "write_audit_event",
        lambda db, **entry: written.append(entry),
    )

    def fails() -> None:
        raise RuntimeError("not installed")

    with Session(create_engine("sqlite://")) as db:
        record_follow_ups.follow_up(
            db, uuid4(), "probe_order: submit", fails, record_id=uuid4()
        )
    (entry,) = written
    assert entry["action"] == record_follow_ups.NOT_DONE
    assert entry["details"]["what"] == "probe_order: submit"


def test_answers_are_read_by_the_kind_of_question() -> None:
    form = FormData([("tick", "true"), ("many", "a"), ("many", "b"), ("note", " ")])
    asked = {
        "tick": FieldType.CHECKBOX,
        "many": FieldType.MULTI_CHOICE,
        "note": FieldType.TEXT,
    }
    assert [answer_of(Question(k, k, t), form) for k, t in asked.items()] == [
        True,
        ("a", "b"),
        None,
    ]
