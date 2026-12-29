"""Tasks that would wait for each other: who presses reads why."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel.lists import SaidRefusal
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def test_two_tasks_that_would_wait_for_each_other(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    rights = frozenset(active_permissions().codes())
    with cast.staff("projects", rights) as ctx:
        make(
            ctx,
            held,
            f"{key}:project",
            "project",
            "project",
            given={"name": "Circle", "code": f"C{held.run[:6]}", "customer_id": ""},
        )
        for name in ("first", "second"):
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "task",
                given={"project_id": held.ids["project"], "title": name},
            )

    def waits(name: str, on: str) -> None:
        with cast.staff("projects", rights) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}-waits",
                f"{name}-waits",
                "task_dependency",
                given={
                    "task_id": held.ids[name],
                    "depends_on_task_id": held.ids[on],
                },
            )

    waits("first", "second")
    with pytest.raises(SaidRefusal) as refused:
        waits("second", "first")
    assert refused.value.word.default == (
        "Tasks would then wait for each other in a circle."
    )
