"""Private cases start as drafts unless entered by a handler. Not run."""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_people import grievance
from dotmac_performance import appeals


@pytest.mark.parametrize("handler", [False, True])
@pytest.mark.parametrize("module", [grievance, appeals])
def test_only_the_internal_entry_path_chooses_the_first_status(
    monkeypatch, module, handler
):
    tenant, employee = uuid4(), uuid4()
    appraisal = SimpleNamespace(
        tenant_id=tenant,
        employee_id=employee,
        id=uuid4(),
        status="completed",
        round_name="Example",
    )
    saved = []
    db = SimpleNamespace(
        get=lambda *args, **kwargs: appraisal, add=saved.append, flush=lambda: None
    )
    ctx = SimpleNamespace(db=db, tenant_id=tenant)
    now = datetime.now(UTC)
    entered = {}
    if handler:
        entered.update(status="raised", sent_at=now, entered_why="Example reason")
    # A form tries to force the opposite of the status chosen by the caller.
    values = {"status": "draft" if handler else "raised"}
    if module is grievance:
        monkeypatch.setattr(grievance, "matters", lambda *_: ["Example"])
        values.update(matter="Example", happened="Example event")
        row = grievance._made(ctx, uuid4(), values, employee, **entered)
    else:
        monkeypatch.setattr(appeals, "_decided", lambda *_: set())
        monkeypatch.setattr(appeals, "_taken", lambda *_: False)
        values.update(appraisal_id=str(appraisal.id), grounds="Example grounds")
        row = appeals._made(ctx, uuid4(), values, employee, in_time=False, **entered)
    assert saved == [row]
    assert row.status == ("raised" if handler else "draft")
    assert row.sent_at == (now if handler else None)
    assert row.entered_why == ("Example reason" if handler else None)
