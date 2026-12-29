"""A job that failed shows as not working in platform health, and as working
again after it next succeeds. The runner's note of the run is written as the
runner writes it. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_durable_timers import jobs
from dotmac_kernel.app_health import NOT_WORKING, WORKING, read_sections
from dotmac_kernel.testing.kind_conformance import World

from app.example.main import app
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J84")
@pytest.mark.journey("E85")
def test_a_failed_job_shows_until_it_succeeds(cast: Cast) -> None:
    catalogue = jobs.JobCatalogue.from_registry(
        app.state.module_registry,
        frozenset(app.state.assembly_spec.disabled_modules),
    )
    entry = catalogue.on(platform=False)[0]

    def ran(generation: int, outcome: str) -> str:
        with cast.staff("administrator", frozenset()) as ctx:
            jobs.record_run(
                ctx.db,
                tenant_id=ctx.tenant_id,
                entry=entry,
                now=ctx.now,
                generation=generation,
                outcome=outcome,
                detail="walk",
            )
        for item in read_sections(app, cast.organisation):
            if item.section.code == "durable_timers.jobs":
                return {line.name: line.state for line in item.lines}["failed"]
        raise AssertionError("the jobs section is not composed")

    assert ran(1, jobs.OUTCOME_FAILED) == NOT_WORKING
    assert ran(2, jobs.OUTCOME_OK) == WORKING
