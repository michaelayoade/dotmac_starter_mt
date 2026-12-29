"""What a record's forms hold beside their boxes, gone through for real.
Written new, not run."""

from __future__ import annotations

import gc
import importlib
import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel import record_kind
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Base
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_network_assurance import definitions as assurance
from dotmac_network_assurance import ticket_link
from dotmac_network_control import definitions
from dotmac_network_control.models import SendPolicy
from dotmac_projects import models as project_models
from dotmac_projects import time_billing
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from tests.record_kind_examples import WRITE, payee_data, payee_kind
from tests.unit.test_device_changes import NOW, held
from tests.unit.test_login_move_all import _three
from tests.unit.test_login_move_all import db as move_db

__all__ = ["held", "move_db"]

_ROOT = Path(__file__).resolve().parents[2]


def _declare_everything() -> None:
    """Every module's declarations and the three applications' own."""
    for name in ("app.assembly", "app.example.assembly", "example_control.assembly"):
        importlib.import_module(name)
    for found in _ROOT.glob("packages/*/src/*/**/manifest.py"):
        parts = found.relative_to(_ROOT).parts[3:]
        importlib.import_module(".".join(parts).removesuffix(".py"))


def test_every_change_form_says_what_it_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    _declare_everything()
    forms = [
        one for one in gc.get_objects() if isinstance(one, record_kind._ChangeForm)
    ]
    assert len({one.data.code for one in forms}) > 200
    # the record's read and the questions' answers need a database
    monkeypatch.setattr(record_kind._ChangeForm, "_open", lambda *a: ((), {}))
    monkeypatch.setattr(record_kind._ChangeForm, "answers", lambda *a: {})
    monkeypatch.setattr(record_kind._Links, "open_to", lambda *a: True)
    ctx: Any = SimpleNamespace()
    for one in forms:
        assert one.held(ctx, str(uuid.uuid4())) == (), one.data.code


def test_what_an_action_shows_stands_on_its_form() -> None:
    line = (T("probe.shown", "Still open"), "2")
    asked: list[str] = []

    def shows(ctx: Any, record_id: str) -> list[tuple[T, str]]:
        asked.append(record_id)
        return [line]

    kind = payee_kind(
        payee_data(),
        actions=(
            record_kind.action(
                "close",
                T("probe.close", "Close"),
                WRITE,
                lambda ctx, record_id, values: None,
                shows=shows,
            ),
        ),
    )
    close = next(a for a in kind.declared.spec.actions if a.code == "close")
    assert close.held is not None
    record = str(uuid.uuid4())
    assert close.held(SimpleNamespace(), record) == (line,)
    assert asked == [record]
    assert close.held(SimpleNamespace(), None) == ()


# ── a real `shows` drawn through the declared action: the lines themselves ──


def _asker(db: Any, tenant: uuid.UUID, *rights: str) -> ListContext:
    return ListContext(
        db=db,
        tenant_id=tenant,
        actor=SimpleNamespace(id=uuid.uuid4()),
        actor_id="person-1",
        now=NOW,
        permissions=frozenset(rights),
        audience="staff",
    )


def _drawn(actions: Any, code: str, ctx: ListContext, record: object) -> list[Any]:
    one = next(a for a in actions if a.code == code)
    return [(label.message_id, value) for label, value in one.held(ctx, str(record))]


def test_a_form_draws_what_the_record_itself_holds() -> None:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {project_models.SCHEMA: None}},
    )
    rate = project_models.ProjectBillingRate
    Base.metadata.create_all(engine, tables=[rate.__table__])
    tenant, project = uuid.uuid4(), uuid.uuid4()
    kind = payee_kind(payee_data(), actions=(time_billing.AGREED_RATE,))
    with Session(engine) as db:
        db.add(
            rate(
                tenant_id=tenant,
                project_id=project,
                holds_from=date(2026, 1, 1),
                currency="NGN",
                rate=Decimal("5000"),
            )
        )
        db.flush()
        assert _drawn(
            kind.declared.spec.actions, "billing_rate", _asker(db, tenant), project
        ) == [("projects.rate.held", "NGN 5000 from 2026-01-01")]
    engine.dispose()


def test_a_form_draws_what_the_press_would_count(move_db, held, monkeypatch) -> None:
    def said(db: Any, domain: Any, key: str, *, tenant_id: Any = None) -> Any:
        return held[key]

    monkeypatch.setattr(definitions, "resolve_value", said)
    tenant = _three(move_db, held)
    policy = move_db.scalar(
        select(SendPolicy).where(
            SendPolicy.tenant_id == tenant, SendPolicy.connection == "new"
        )
    )
    assert _drawn(
        definitions.SENDING.kind.declared.spec.actions,
        "move_all",
        _asker(move_db, tenant),
        policy.id,
    ) == [
        ("network_control.shown.logins", "3"),
        ("network_control.shown.already_here", "0"),
        ("network_control.shown.already_moving", "0"),
        ("network_control.shown.group", "2"),
        ("network_control.shown.runs", "2"),
    ]


def test_a_form_draws_what_another_module_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def earlier(db: Any, tenant_id: uuid.UUID, incident_id: uuid.UUID) -> list[Any]:
        return [SimpleNamespace(number="T-1", title="Line down")]

    monkeypatch.setattr(ticket_link, "earlier_tickets", earlier)
    monkeypatch.setattr(assurance, "_keeper", lambda: ticket_link._Tickets())
    actions = assurance.INCIDENT.kind.declared.spec.actions
    ctx = _asker(None, uuid.uuid4(), "ticketing.read")
    assert _drawn(actions, "link_earlier", ctx, uuid.uuid4()) == [
        ("network_assurance.shown.earlier", "T-1: Line down")
    ]
    without = _asker(None, uuid.uuid4())
    assert _drawn(actions, "link_earlier", without, uuid.uuid4()) == []
