"""The administrator sees whether the sign-in server answers: the connection's
line on App health says it works, and once the server is gone the next read
fails and the line says it does not. In between, a report of a session nobody
saw arrives late: App health leads to the list of such reports, where the
network operator reads it and only it. Stood in: the server's own database,
under the real connector. Written new, not run.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from dotmac_kernel.app_health import NOT_WORKING, WORKING, read_sections
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_access.models import AccountingObservation

from app.example.main import app
from tests.scenarios.browser import browsers, said
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.staff_browser import signs_in
from tests.scenarios.test_customer_device import app_key  # noqa: F401
from tests.scenarios.test_device_through_the_acs import own_address  # noqa: F401
from tests.scenarios.test_refused_sign_ins import (
    OPERATOR,
    _server_rows,
    _sign_in_server,
)

_SECTION = "network_access.reports_of_no_session"
_LIST = "/admin/records/access_session_unmatched"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _state(cast: Cast, name: str) -> str:
    (section,) = [
        one
        for one in read_sections(app, cast.organisation)
        if one.section.code == "integration.connections"
    ]
    (line,) = [one for one in section.lines if one.name == f"freeradius: {name}"]
    return line.state


def _reported(
    engine: sa.Engine,
    row: int,
    unique: str,
    login: str,
    *,
    began: int,
    last: int,
    stopped: bool,
) -> None:
    """One accounting row of the server's own, its times in minutes ago."""
    now = datetime.now(UTC).replace(tzinfo=None)

    def ago(minutes: int) -> str:
        moment = now - timedelta(minutes=minutes)
        return moment.isoformat(sep=" ", timespec="microseconds")

    with engine.begin() as far:
        far.execute(
            sa.text(
                "INSERT INTO radacct VALUES (:row, 'walk-number', :unique, "
                ":login, '192.0.2.1', :began, :last, :stop, :seconds, 10, 20, "
                "NULL)"
            ),
            {
                "row": row,
                "unique": unique,
                "login": login,
                "began": ago(began),
                "last": ago(last),
                "stop": ago(last) if stopped else None,
                "seconds": (began - last) * 60,
            },
        )


def _kept(cast: Cast) -> list[AccountingObservation]:
    """Only looks: which reports are stored, to find them on the page."""
    with cast.staff("reading what is stored", frozenset()) as ctx:
        return list(
            ctx.db.scalars(
                sa.select(AccountingObservation).where(
                    AccountingObservation.tenant_id == ctx.tenant_id
                )
            )
        )


@pytest.mark.journey("J28")
@pytest.mark.usefixtures("app_key", "own_address")
def test_a_sign_in_server_that_stops_answering_is_said(
    cast: Cast, tmp_path: Path
) -> None:
    held = Held()
    name = f"Walk sign-in server {held.run[:8]}"
    engine = _server_rows(tmp_path)
    login = f"walk-{held.run[:8]}@made-up"
    _reported(engine, 1, "walk-running", login, began=11, last=1, stopped=False)
    with _sign_in_server(cast, held, engine) as read:
        read()
        assert _state(cast, name) == WORKING
        # the stop of an earlier session with the same number, never seen
        # running, comes after the running one's report and is older than it
        _reported(engine, 2, "walk-earlier", login, began=62, last=2, stopped=True)
        read()
        (missed,) = (row for row in _kept(cast) if row.session_id is None)
        (counted,) = (row for row in _kept(cast) if row.session_id is not None)
        with browsers(cast) as another:
            office, operator = another(), another()
            signs_in(cast, held, office, "health reader", "admin")
            health = office.open("/admin/app-health")
            _, found, after = health.text.partition(f'data-section="{_SECTION}"')
            assert found, "App health says nothing of the report"
            section = after.split('data-section="')[0]
            assert f"Sign-in connection {str(missed.connection_ref)[:8]}" in section
            link = re.search(rf'href="([^"]*{_LIST})"', section)
            assert link, "the line does not lead to the list"
            signs_in(cast, held, operator, *OPERATOR)
            page = operator.open(link.group(1))
            assert str(missed.id) in page.text, "the report is not listed"
            assert str(counted.id) not in page.text, "a session's report is listed"
            assert said(page, "192.0.2.1"), "where is not said"
            assert not said(page, login), "a login's name is shown"
        with engine.begin() as far:
            for table in sa.inspect(far).get_table_names():
                far.execute(sa.text(f'DROP TABLE "{table}"'))
        read("failed:connector_raised")
        assert _state(cast, name) == NOT_WORKING
        with browsers(cast) as another:
            office = another()
            signs_in(cast, held, office, "office admin", "admin")
            page = office.open("/admin/app-health")
            assert said(page, name), "the server is not on App health"
