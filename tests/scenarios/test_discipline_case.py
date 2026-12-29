"""A discipline case: written, opened to the person, answered by them from their
own page, decided and closed; the decision is withdrawn. It is not decided while
they still have days to answer, and nobody else answers for them. Written new,
not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.datasets import OWN
from dotmac_kernel.exceptions import NotFoundError
from dotmac_kernel.lists import SaidRefusal
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.hired_staff import HR_MANAGER, employed, own_address
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, pressable

__all__ = ["own_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E51")
def test_a_case_is_decided_and_closed(cast: Cast, own_address: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    worker = employed(cast, held, key, "employee")
    with cast.acting(*HR_MANAGER) as ctx:
        make(
            ctx,
            held,
            f"{key}:case",
            "case",
            "discipline_case",
            given={
                "employee_id": held.ids["employee"],
                "title": "Late three times",
                "details": "Made up.",
            },
        )
    with cast.acting(*HR_MANAGER) as ctx:
        act(ctx, held, f"{key}:open", "case", "discipline_case", "open")
    case = UUID(held.ids["case"])
    decision = {"decision": "A written warning"}
    # the person still has days
    with (
        cast.acting(*HR_MANAGER) as ctx,
        pytest.raises(SaidRefusal) as said,
    ):
        act(
            ctx,
            held,
            f"{key}:early",
            "case",
            "discipline_case",
            "decide",
            values=decision,
        )
    assert said.value.word.default.startswith("The person has until ")
    reply = {"reply": "The bus was late. Made up."}
    # it is not about them
    with (
        cast.outside(OWN, cast.person("third worker")) as ctx,
        pytest.raises(NotFoundError, match="The record is not there"),
    ):
        carry_out(
            ctx,
            kind("discipline_case").model,
            "answer",
            case,
            key=f"{key}:other",
            values=reply,
        )
    with cast.outside(OWN, worker) as ctx:
        carry_out(
            ctx,
            kind("discipline_case").model,
            "answer",
            case,
            key=f"{key}:answer",
            values=reply,
        )
    for step, values in (("decide", decision), ("close", {"why": "Decided and told"})):
        with cast.acting(*HR_MANAGER) as ctx:
            act(
                ctx,
                held,
                f"{key}:{step}",
                "case",
                "discipline_case",
                step,
                values=values,
            )
    with cast.acting(*HR_MANAGER) as ctx:
        left = pressable(ctx, "discipline_case", held.ids["case"])
        assert not left & {"open", "decide", "close"}, "a closed case moves again"
        row = ctx.db.get(kind("discipline_case").model, case)
        assert row.answer == reply["reply"], "their answer is not kept"
    with cast.acting(*HR_MANAGER) as ctx:
        act(
            ctx,
            held,
            f"{key}:withdraw",
            "case",
            "discipline_case",
            "withdraw_decision",
            values={"grounds": "The bus company confirmed it. Made up."},
        )
    with cast.acting(*HR_MANAGER) as ctx:
        row = ctx.db.get(kind("discipline_case").model, case)
        assert row.status == "withdrawn"
        assert row.outcome == decision["decision"], "the decision is not kept"
        assert row.withdrawn_why and row.withdrawn_at
        assert "decide" not in pressable(ctx, "discipline_case", held.ids["case"])
