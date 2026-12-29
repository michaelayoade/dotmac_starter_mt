"""One call sets the end of the listed subscriptions, by the asker's own road.

Not run: testing is off."""

from __future__ import annotations

import uuid
from contextlib import nullcontext
from datetime import date
from types import SimpleNamespace

import pytest
from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import STAFF
from dotmac_subscriptions import contract_end

DAY = date(2027, 3, 31)


@pytest.mark.parametrize(
    ("audience", "step", "reason"),
    [(STAFF, "end_on", "Notice given"), ("customer", "ask_to_end", "")],
)
def test_each_asker_goes_by_their_own_step(monkeypatch, audience, step, reason) -> None:
    done: list = []
    held, free = uuid.uuid4(), uuid.uuid4()

    def carry(ctx, model, code, record_id, **said):
        if record_id == held:
            raise ConflictError("Another step is planned; drop it first.")
        done.append((code, record_id, said["reason"], said["values"]))

    monkeypatch.setattr(contract_end, "carry_out", carry)
    ctx = SimpleNamespace(
        audience=audience,
        db=SimpleNamespace(
            begin_nested=nullcontext,
            get=lambda *_: SimpleNamespace(planned_step=None),
        ),
    )
    refused = contract_end.end_on_day(
        ctx, [held, free], DAY, reason="Notice given", key=Key("form", "x")
    )
    assert done == [(step, free, reason, {"last_day": DAY})]
    assert list(refused) == [held]


@pytest.mark.parametrize(
    ("before", "marked"), [(None, True), ("end", False), ("suspend", False)]
)
def test_only_an_end_this_call_planned_is_marked(monkeypatch, before, marked) -> None:
    held = SimpleNamespace(planned_step=before, planned_key=None)
    monkeypatch.setattr(
        contract_end,
        "carry_out",
        lambda *a, **k: setattr(held, "planned_step", "end"),
    )
    db = SimpleNamespace(
        begin_nested=nullcontext, get=lambda *_: held, flush=lambda: None
    )
    one = uuid.uuid4()
    contract_end.end_on_day(
        SimpleNamespace(audience=STAFF, db=db),
        [one],
        DAY,
        reason="Notice given",
        key=Key("form", "x"),
    )
    assert held.planned_key == (f"form:x:{one}" if marked else None)


@pytest.mark.parametrize(
    ("audience", "step"), [(STAFF, "keep_running"), ("customer", "withdraw_end")]
)
def test_taking_back_goes_by_the_askers_own_step(monkeypatch, audience, step) -> None:
    done: list = []
    one = uuid.uuid4()
    monkeypatch.setattr(
        contract_end,
        "carry_out",
        lambda ctx, model, code, record_id, **said: done.append((code, record_id)),
    )
    db = SimpleNamespace(
        begin_nested=nullcontext,
        scalars=lambda _query: SimpleNamespace(all=lambda: [one]),
    )
    ctx = SimpleNamespace(audience=audience, db=db, tenant_id=uuid.uuid4())
    assert not contract_end.take_back_end(ctx, reason="Back", key=Key("form", "x"))
    assert done == [(step, one)]
