"""A network module is switched off and on again: what is still open is said
before, and nothing is lost after. Switching takes a restart, so only what is
said before is played.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel.module_choice import preview
from dotmac_kernel.testing.kind_conformance import World

from app.example.assembly import assembly
from tests.scenarios.equipment import login_for
from tests.scenarios.journey import Held, Missing, gap
from tests.scenarios.people import Cast
from tests.scenarios.running import paying_customer


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def test_switching_off_says_what_is_still_open(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service = paying_customer(cast, held, key)
    login_for(cast, held, key, service)
    said = dict(preview(assembly.modules, {"network_access"}, set()))
    lines = " ".join(said.get("network_access", ()))
    assert "login" in lines.lower(), "the logins still on are not said"
    assert "could not" not in lines, "what is open could not be counted"
    raise Missing(
        "a module off and on, not fully played:\n"
        + "\n".join(
            (
                gap(
                    "kernel",
                    "a running switch off and on, to play that records and events "
                    "come back",
                ),
                gap("network access", "refused or told while logins are on"),
            )
        )
    )
