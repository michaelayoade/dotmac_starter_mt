"""Work said not good: the visit is open again, nothing is approved for pay, and
the step is open unless work has gone on. Written new, not run.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_projects import finishing
from dotmac_work_orders import figures, wiring

_NOW = datetime(2026, 12, 1, tzinfo=UTC)


def _done_visit() -> Any:
    return SimpleNamespace(
        tenant_id=uuid.uuid4(),
        id=uuid.uuid4(),
        completed_at=_NOW,
        earning_approved_at=_NOW,
        signoff="signed",
        signoff_reason=None,
        signoff_by="typed_in",
        signed_name="Made-up person",
        signed_at=_NOW,
        scheduled_start=_NOW,
        scheduled_end=_NOW,
        installer_id=uuid.uuid4(),
    )


@pytest.mark.parametrize("to_planner", [False, True])
def test_sent_back_it_is_neither_done_nor_payable(
    monkeypatch: pytest.MonkeyPatch, to_planner: bool
) -> None:
    said: list[str] = []
    monkeypatch.setattr(
        wiring, "object_session", lambda _row: SimpleNamespace(connection=lambda: None)
    )
    monkeypatch.setattr(wiring, "keep", lambda c, row, what, **k: said.append(what))
    monkeypatch.setattr(wiring, "_say", lambda row, event: said.append(event))
    monkeypatch.setattr(wiring, "told_sent_back", lambda *a: said.append("told"))
    row = _done_visit()
    installer = row.installer_id
    value: Any = SimpleNamespace(reason="The cable is loose")
    rule = wiring._back_to_planner if to_planner else wiring._sent_back
    rule(None, row, value, _NOW)  # type: ignore[arg-type]
    assert row.completed_at is None and row.earning_approved_at is None
    assert row.signoff is None and row.installer_id == installer
    assert (row.scheduled_start is None) is to_planner
    assert said[:2] == ["sent_back", "work_orders.visit.sent_back.v1"]
    assert ("told" in said) is not to_planner


@pytest.mark.parametrize(("gone_on", "status"), [(False, "todo"), (True, "done")])
def test_the_step_opens_again_unless_work_went_on(
    monkeypatch: pytest.MonkeyPatch, gone_on: bool, status: str
) -> None:
    task = SimpleNamespace(
        is_active=True, status="done", completed_at=_NOW, sent_back_because=None
    )
    monkeypatch.setattr(finishing, "resolve", lambda *a, **k: True)
    monkeypatch.setattr(finishing, "_gone_on", lambda *a: gone_on)

    class _Acting:
        def __init__(self, *a: object, **k: object) -> None: ...

        def __enter__(self) -> None: ...

        def __exit__(self, *a: object) -> None: ...

    monkeypatch.setattr(finishing, "acting", _Acting)
    db: Any = SimpleNamespace(scalar=lambda *_: task, flush=lambda: None)
    event = SimpleNamespace(
        tenant_id=uuid.uuid4(), payload={"task_id": str(uuid.uuid4())}
    )
    finishing.visit_sent_back(event, db)
    assert task.status == status and task.sent_back_because


def test_a_step_finished_after_the_send_back_stays_done(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = SimpleNamespace(
        is_active=True, status="done", completed_at=_NOW, sent_back_because=None
    )
    monkeypatch.setattr(finishing, "resolve", lambda *a, **k: True)
    db: Any = SimpleNamespace(scalar=lambda *_: task, flush=lambda: None)
    event = SimpleNamespace(
        tenant_id=uuid.uuid4(),
        payload={
            "task_id": str(uuid.uuid4()),
            "sent_back_at": (_NOW - timedelta(hours=1)).isoformat(),
        },
    )
    finishing.visit_sent_back(event, db)
    assert task.status == "done" and task.sent_back_because is None


@pytest.mark.parametrize("says_when", [True, False])
def test_both_events_late_the_refused_step_opens_again(
    monkeypatch: pytest.MonkeyPatch, says_when: bool
) -> None:
    done, sent_back = _NOW - timedelta(minutes=10), _NOW - timedelta(minutes=5)
    task = SimpleNamespace(
        is_active=True,
        status="todo",
        completed_at=None,
        sent_back_because=None,
        starts_service=False,
    )
    monkeypatch.setattr(finishing, "resolve", lambda *a, **k: True)
    for name in ("has_open_part", "waits_for_another", "_gone_on"):
        monkeypatch.setattr(finishing, name, lambda *a: False)
    monkeypatch.setattr(finishing, "say_installed", lambda *a: None)

    class _Acting:
        def __init__(self, *a: object, **k: object) -> None: ...

        def __enter__(self) -> None: ...

        def __exit__(self, *a: object) -> None: ...

    monkeypatch.setattr(finishing, "acting", _Acting)
    db: Any = SimpleNamespace(scalar=lambda *_: task, flush=lambda: None)
    tenant_id, task_id = uuid.uuid4(), str(uuid.uuid4())

    def heard(**payload: str) -> Any:
        return SimpleNamespace(
            tenant_id=tenant_id,
            created_at=done,
            payload={"task_id": task_id, **payload},
        )

    finishing.visit_done(
        heard(**({"done_at": done.isoformat()} if says_when else {})), db
    )
    assert task.completed_at == done
    finishing.visit_sent_back(heard(sent_back_at=sent_back.isoformat()), db)
    assert task.status == "todo" and task.completed_at is None


def _stands_in(monkeypatch: pytest.MonkeyPatch, task: Any, now_at: Any) -> Any:
    """The step held, and a visit that is finished at ``now_at`` as it stands."""
    monkeypatch.setattr(finishing, "resolve", lambda *a, **k: True)
    for name in ("has_open_part", "waits_for_another", "_gone_on"):
        monkeypatch.setattr(finishing, name, lambda *a: False)
    monkeypatch.setattr(finishing, "say_installed", lambda *a: None)
    visit = SimpleNamespace(finished_at=lambda *a: now_at)
    monkeypatch.setattr(finishing, "partner", lambda point: visit)

    class _Acting:
        def __init__(self, *a: object, **k: object) -> None: ...

        def __enter__(self) -> None: ...

        def __exit__(self, *a: object) -> None: ...

    monkeypatch.setattr(finishing, "acting", _Acting)
    return SimpleNamespace(scalar=lambda *_: task, flush=lambda: None)


def _heard(**payload: str) -> Any:
    said = {"task_id": str(uuid.uuid4()), "visit_id": str(uuid.uuid4()), **payload}
    return SimpleNamespace(tenant_id=uuid.uuid4(), payload=said)


def test_done_again_then_the_old_send_back_leaves_the_step_done(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, sent_back = _NOW - timedelta(minutes=20), _NOW - timedelta(minutes=15)
    task = SimpleNamespace(
        is_active=True,
        status="todo",
        completed_at=None,
        sent_back_because=None,
        starts_service=False,
    )
    db = _stands_in(monkeypatch, task, _NOW)
    finishing.visit_done(_heard(done_at=first.isoformat()), db)
    assert task.status == "done" and task.completed_at == _NOW
    # its own moment is before the send-back: only the visit says it is done
    task.completed_at = first
    finishing.visit_sent_back(_heard(sent_back_at=sent_back.isoformat()), db)
    assert task.status == "done" and task.sent_back_because is None


def test_a_done_heard_after_its_send_back_finishes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    done, sent_back = _NOW - timedelta(minutes=10), _NOW - timedelta(minutes=5)
    task = SimpleNamespace(
        is_active=True, status="todo", completed_at=None, sent_back_because=None
    )
    db = _stands_in(monkeypatch, task, None)
    finishing.visit_sent_back(_heard(sent_back_at=sent_back.isoformat()), db)
    finishing.visit_done(_heard(done_at=done.isoformat()), db)
    assert task.status == "todo" and task.completed_at is None


def test_a_visit_sent_back_was_not_right_the_first_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = SimpleNamespace(
        id=uuid.uuid4(), work_type="repair", service_ref="s", completed_at=_NOW
    )
    monkeypatch.setattr(figures, "resolve_value", lambda *a, **k: 36500)
    monkeypatch.setattr(figures, "_visits", lambda *a: [row])
    db: Any = SimpleNamespace(scalars=lambda *_: [row.id])
    scope = SimpleNamespace(tenant_id=uuid.uuid4())
    # said at once, although the days after it are not over
    assert figures._right_first(db, scope, [row.id], None) == {row.id: False}
