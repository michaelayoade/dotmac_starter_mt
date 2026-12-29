"""One rule from its event to its action, against a database: once per event,
not after the maker lost a right, a preview that writes nothing, two rules that
set each other off, and the one stop.

The rights of the maker are stood in for, so that a test can take one away; the
records, the rules, the runs and the history are the database's own.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_record import set_audit_actor
from dotmac_kernel.automation_port import Effect, offer_effect
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    kind,
    none,
    protection_sql,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.models import Base
from dotmac_kernel.settings_models import DomainSetting
from dotmac_workflow_runtime import automations as rules
from dotmac_workflow_runtime.automation_models import (
    AutomationRule,
    AutomationRuleVersion,
    AutomationRun,
)
from sqlalchemy import create_engine, func, select
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Mapped, Session

from tests.test_attach_modules_pg import (  # noqa: F401
    _restore_process_catalogues,
    database,
)

_ALL = Use.LIST | Use.CREATE | Use.CHANGE


class Ruled(Record):
    __tablename__ = "zz_ruled"
    __table_args__: ClassVar = {"schema": "mod_zzr"}
    __kind__ = kind(
        "zz_ruled",
        "Ruled",
        read="zzr.ruled.read",
        change="zzr.ruled.change",
        lifecycle=none("kept"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
    )
    name: Mapped[str] = text("Name", 80, uses=_ALL)
    size: Mapped[int] = whole("Size", uses=_ALL)
    rank: Mapped[int] = whole("Rank", uses=_ALL)


resource(Ruled)


def _raise_field(name: str) -> Any:
    def run(ctx: Any, about: Any, values: Any, key: str) -> str:
        row = ctx.db.get(Ruled, about.record_id)
        setattr(row, name, getattr(row, name) + 1)
        ctx.db.flush()
        return "raised"

    return run


offer_effect(
    Effect("zzr.size", "Raise size", "zzr.ruled.change", (), _raise_field("size"))
)
offer_effect(
    Effect("zzr.rank", "Raise rank", "zzr.ruled.change", (), _raise_field("rank"))
)

MAKER = uuid.uuid4()


@pytest.fixture
def world(database, _restore_process_catalogues, monkeypatch):  # noqa: F811
    held = {rules.MANAGE, "zzr.ruled.read", "zzr.ruled.change"}
    stop = {"on": False}
    monkeypatch.setattr(rules, "holds", lambda db, t, person, code: code in held)
    monkeypatch.setattr(
        rules, "held_of", lambda db, t, person, codes: frozenset(held & set(codes))
    )
    monkeypatch.setattr(rules, "own_sign_in", lambda: True)
    monkeypatch.setattr(
        rules, "person_now", lambda *a: SimpleNamespace(display_name="Made Up")
    )
    monkeypatch.setattr(rules, "stopped", lambda db, tenant: stop["on"])

    admin = create_engine(database["super"])
    tables = [
        m.__table__
        for m in (Ruled, AutomationRule, AutomationRuleVersion, AutomationRun)
    ]
    with admin.begin() as connection:
        for schema in ("mod_zzr", "mod_workflow"):
            connection.execute(sql_text(f"CREATE SCHEMA IF NOT EXISTS {schema}"))
    Base.metadata.create_all(admin, tables=tables)
    with admin.begin() as connection:
        for statement in protection_sql(Ruled.__table__):
            connection.execute(sql_text(statement))
    tenant = uuid.uuid4()
    with admin.begin() as connection:
        connection.execute(
            sql_text(
                "INSERT INTO public.tenants (id, name, slug, is_active) "
                "VALUES (:id, :slug, :slug, true)"
            ),
            {"id": tenant, "slug": tenant.hex[:8]},
        )

    @contextmanager
    def transaction() -> Iterator[Session]:
        with Session(admin) as db, db.begin():
            set_audit_actor(
                db, actor_type="user", actor_id=str(MAKER), tenant_id=tenant
            )
            yield db

    yield SimpleNamespace(tenant=tenant, do=transaction, held=held, stop=stop)
    admin.dispose()


def _publish(world: Any, event: str, effect: str, name: str = "Rule") -> uuid.UUID:
    with world.do() as db:
        rule = rules.save_rule(
            db,
            world.tenant,
            MAKER,
            rules.RuleInput(name, "zz_ruled", event, effect),
        )
        rules.publish(db, world.tenant, MAKER, rule.id, 1)
        return rule.id


def _record(world: Any) -> uuid.UUID:
    record_id = uuid.uuid4()
    with world.do() as db:
        db.add(Ruled(id=record_id, tenant_id=world.tenant, name="one", size=0, rank=0))
    return record_id


def _run(world: Any) -> int:
    with world.do() as db:
        now = db.scalar(select(func.now()))
    return rules.run_due(world.do, world.tenant, now=now)


def _runs(world: Any) -> list[tuple[str, str]]:
    with world.do() as db:
        return [
            (r.status, r.outcome)
            for r in db.scalars(select(AutomationRun).order_by(AutomationRun.made_at))
        ]


def test_an_event_does_the_action(world: Any) -> None:
    _publish(world, "made", "zzr.size")
    record_id = _record(world)
    assert _run(world) == 1
    with world.do() as db:
        assert db.get(Ruled, record_id).size == 1
    assert _runs(world) == [("done", "raised")]


def test_the_same_event_twice_is_one_run(world: Any) -> None:
    _publish(world, "changed", "zzr.rank")
    record_id = _record(world)
    with world.do() as db:
        row = db.get(Ruled, record_id)
        row.name = "two"
        db.flush()
        row.name = "three"
    assert len(_runs(world)) == 1
    _run(world)
    with world.do() as db:
        assert db.get(Ruled, record_id).rank == 1


def test_a_maker_who_lost_the_right_stops_the_rule(world: Any) -> None:
    rule_id = _publish(world, "made", "zzr.size")
    record_id = _record(world)
    world.held.discard("zzr.ruled.change")
    _run(world)
    with world.do() as db:
        assert db.get(Ruled, record_id).size == 0
        assert db.get(AutomationRule, rule_id).paused_reason
    assert [status for status, _ in _runs(world)] == ["skipped"]


def test_a_preview_writes_nothing(world: Any) -> None:
    _record(world)
    given = rules.RuleInput("Rule", "zz_ruled", "made", "zzr.size")
    with world.do() as db:
        before = db.scalar(select(func.count()).select_from(AuditEvent))
        past = rules.past_events(db, world.tenant, MAKER, given)
        seen = rules.preview(db, world.tenant, MAKER, given, str(past[0].id))
        assert seen.acts and seen.would == "Raise size"
        assert not db.new and not db.dirty
        assert db.scalar(select(func.count()).select_from(AuditEvent)) == before
    assert _runs(world) == []


def test_two_rules_that_set_each_other_off_come_to_an_end(world: Any) -> None:
    _publish(world, "changed", "zzr.size", "first")
    _publish(world, "changed", "zzr.rank", "second")
    record_id = _record(world)
    with world.do() as db:
        db.get(Ruled, record_id).name = "two"
    assert _run(world) < 100
    assert "waiting" not in [status for status, _ in _runs(world)]
    with world.do() as db:
        row = db.get(Ruled, record_id)
        # each rule at most once in one line of rules that led here
        assert (row.size, row.rank) == (2, 2)


def test_while_stopped_nothing_runs_and_nothing_is_left(world: Any) -> None:
    _publish(world, "made", "zzr.size")
    record_id = _record(world)
    world.stop["on"] = True
    _run(world)
    world.stop["on"] = False
    assert _run(world) == 0
    with world.do() as db:
        assert db.get(Ruled, record_id).size == 0
    assert _runs(world) == [("skipped", rules.STOPPED_OUTCOME)]


def test_a_save_made_before_the_stop_was_lifted_does_not_run(world: Any) -> None:
    _publish(world, "made", "zzr.size")
    record_id = _record(world)
    with world.do() as db:  # lifted after the save, before any round
        db.add(
            DomainSetting(
                tenant_id=world.tenant,
                scope_kind="tenant",
                domain=rules.DOMAIN,
                key=rules.ALL_STOPPED.key,
                value_type="boolean",
                value_text="false",
                updated_at=datetime.now(UTC) + timedelta(minutes=1),
            )
        )
    _run(world)
    with world.do() as db:
        assert db.get(Ruled, record_id).size == 0
