"""The administrator opens the health page: every part answers, or says it is
read elsewhere.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel.app_health import WORKING, health_sections, read_sections
from dotmac_kernel.testing.kind_conformance import World

from app.example.main import app
from tests.scenarios.browser import browsers, said
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.portal_link import app_address  # noqa: F401
from tests.scenarios.staff_browser import signs_in


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J84")
@pytest.mark.journey("E85")
@pytest.mark.usefixtures("app_address")
def test_every_health_section_answers(cast: Cast) -> None:
    wanted = [section.code for _, section in health_sections(app)]
    assert wanted, "no health section is composed"
    read = read_sections(app, cast.organisation)
    assert [item.section.code for item in read] == wanted
    for item in read:
        assert item.elsewhere or item.lines is not None, item.section.code
    states = {
        (item.section.code, line.name): line.state
        for item in read
        for line in item.lines
    }
    # the application is running: the administrator reads that something works
    assert WORKING in states.values(), states
    held = Held()
    with browsers(cast) as another:
        office = another()
        signs_in(cast, held, office, "office admin", "admin")
        page = office.open("/admin/app-health")
        for item in read:
            title = item.section.title.default
            assert said(page, title), f"the page does not show {title}"
