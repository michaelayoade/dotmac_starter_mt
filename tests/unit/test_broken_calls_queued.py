"""A link's message and a value check are queued (D-1802).
Each case goes through the caller; what is stood in for lies below the call or
has its real signature."""

from __future__ import annotations

import inspect
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import payslip_mail

_NOW = datetime(2027, 3, 15, 12, tzinfo=UTC)


def test_the_payslip_address_is_asked_to_be_confirmed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = inspect.signature(payslip_mail.create_dispatch)
    sent: list[dict[str, Any]] = []

    def dispatch(*args: Any, **how: Any) -> None:
        sent.append(real.bind(*args, **how).arguments)

    held = SimpleNamespace(address="a@example.test")
    monkeypatch.setattr(
        payslip_mail, "_held", stand_in(payslip_mail._held, lambda *a: held)
    )
    monkeypatch.setattr(
        payslip_mail,
        "_base",
        stand_in(payslip_mail._base, lambda *a: "https://example.test"),
    )
    monkeypatch.setattr(
        payslip_mail, "_links_since", stand_in(payslip_mail._links_since, lambda *a: [])
    )
    monkeypatch.setattr(
        payslip_mail,
        "end_links",
        stand_in(payslip_mail.end_links, lambda db, **k: None),
    )
    monkeypatch.setattr(
        payslip_mail,
        "make_link",
        stand_in(payslip_mail.make_link, lambda db, **k: "/link#made-up"),
    )
    monkeypatch.setattr(
        payslip_mail,
        "create_dispatch",
        stand_in(payslip_mail.create_dispatch, dispatch),
    )
    employee: Any = SimpleNamespace(employee_id=uuid4())
    payslip_mail._ask_to_confirm(None, uuid4(), employee, uuid4(), _NOW)  # type: ignore[arg-type]
    assert [(m["address"], m["on_conflict"]) for m in sent] == [
        ("a@example.test", "return_existing")
    ]


def test_a_check_with_a_provider_is_queued(monkeypatch: pytest.MonkeyPatch) -> None:
    timers = pytest.importorskip("dotmac_durable_timers")
    checks = pytest.importorskip("dotmac_integration.checks")
    real = inspect.signature(timers.enqueue_task)
    queued: list[dict[str, Any]] = []

    def enqueue(*args: Any, **how: Any) -> None:
        queued.append(real.bind(*args, **how).arguments)

    connection = SimpleNamespace(id=uuid4(), connector_key="made_up")
    monkeypatch.setattr(timers, "enqueue_task", enqueue)
    monkeypatch.setattr(checks, "_within_limit", lambda *a: None)
    monkeypatch.setattr(checks, "needs_consent", lambda *a: False)
    monkeypatch.setattr(checks, "_own", lambda *a: "")
    monkeypatch.setattr(checks, "_serving", lambda *a: (connection,))
    monkeypatch.setattr(checks, "seal_secret", lambda *a: "sealed")
    monkeypatch.setattr(checks, "record_operation", lambda db, **k: None)
    db: Any = SimpleNamespace(add=lambda _row: None, flush=lambda: None)
    tenant = uuid4()
    check_id = checks._start(
        db,
        tenant_id=tenant,
        capability_id="identity.check",
        subject=checks.Subject("made_up", "1", "account_number"),
        last_four="0000",
        mark="mark",
        question={},
        expected_name="",
        asked_by=uuid4(),
    )
    assert [(q["tenant_id"], q["task"], q["args"]) for q in queued] == [
        (
            tenant,
            checks.TASK,
            {"check_id": str(check_id), "slot": str(connection.id)},
        )
    ]
