"""A queue or a ready answer that something still uses refuses to end."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import dotmac_inbox.screens.ends as inbox_ends
import dotmac_inbox_operations.screens.ends as queue_ends
import pytest
from dotmac_kernel.lists import FieldErrors


def _ctx(
    waiting: int = 0, names: tuple[str, ...] = (), held: int = 0
) -> SimpleNamespace:
    tenant = uuid4()
    counts = iter((waiting, held))  # the queue's two counts, in their order
    db = SimpleNamespace(
        get=lambda *a, **k: SimpleNamespace(tenant_id=tenant, active=True),
        scalar=lambda query: next(counts),
        scalars=lambda query: SimpleNamespace(all=lambda: list(names)),
    )
    return SimpleNamespace(db=db, tenant_id=tenant)


@pytest.mark.parametrize(
    "held", [_ctx(waiting=2), _ctx(held=1), _ctx(names=("whatsapp",))]
)
def test_a_queue_still_used_stays(held) -> None:
    with pytest.raises(FieldErrors):
        queue_ends.queue(held, uuid4(), {"active": False})


def test_an_unused_queue_ends_and_other_changes_pass() -> None:
    queue_ends.queue(_ctx(), uuid4(), {"active": False})
    queue_ends.queue(_ctx(waiting=2), uuid4(), {"name": "made-up"})


def test_a_ready_answer_names_the_steps_that_use_it() -> None:
    with pytest.raises(FieldErrors) as refused:
        inbox_ends.ready_answer(
            _ctx(names=("made-up steps",)), uuid4(), {"active": False}
        )
    assert refused.value.errors["active"].params == {"what": "made-up steps"}
