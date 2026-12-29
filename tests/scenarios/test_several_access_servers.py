"""Two access servers use the same session number: both sessions are kept, and
closing goes to the right one. Then an administrator connects two sign-in
servers on the connection pages, and both report one number of one access
server: each session keeps the connection it came through and its start.

Stand-in, for the two sign-in servers' databases only: each holds the one
accounting row it is set up with. Written new, not run.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from dotmac_connector_freeradius.database import SqlAlchemyRadiusDb
from dotmac_connector_freeradius.plugin import FreeRadiusConnector
from dotmac_integration import ConnectorRegistry, connector_source
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_access.contracts import RecordAccounting
from dotmac_network_access.models import AccessSession
from dotmac_network_access.service import AccessError, record_accounting
from sqlalchemy import select

from tests.scenarios.browser import browsers
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.queued import run_queued
from tests.scenarios.staff_browser import signs_in
from tests.scenarios.test_customer_device import app_key  # noqa: F401
from tests.scenarios.test_device_through_the_acs import own_address  # noqa: F401
from tests.scenarios.test_ip_addresses import _SIGN_IN_TABLES

_FLOW = "radius_sessions"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J28")
def test_the_same_number_on_two_servers(cast: Cast) -> None:
    held = Held()
    number = f"s-{held.run[:8]}"

    def said(nas: str, subject: str, what: str) -> None:
        with cast.staff("collector", frozenset()) as ctx:
            record_accounting(
                ctx.db,
                tenant_id=ctx.tenant_id,
                command=RecordAccounting(
                    subject,
                    nas,
                    number,
                    what,
                    10,
                    20,
                    60,
                    "walk",
                    datetime.now(UTC),
                    f"{held.run}:{nas}:{what}",
                ),
            )

    said("nas-a", "one", "start")
    said("nas-b", "two", "start")
    said("nas-b", "two", "stop")
    with cast.staff("collector", frozenset()) as ctx:
        states = {
            row.nas_ref: row.state for row in ctx.db.scalars(select(AccessSession))
        }
    assert states == {"nas-a": "active", "nas-b": "closed"}, states
    # the second server's stop arrives again: nothing changes on either
    said("nas-b", "two", "stop")
    with cast.staff("collector", frozenset()) as ctx:
        again = {
            row.nas_ref: row.state for row in ctx.db.scalars(select(AccessSession))
        }
    assert again == states, "a record sent again changed a session"
    # a record that names no server is refused and keeps nothing
    with pytest.raises(AccessError, match="NAS reference"):
        said("", "four", "start")
    with cast.staff("collector", frozenset()) as ctx:
        assert len(ctx.db.scalars(select(AccessSession)).all()) == 2
    # the first server uses the number again later: a new session
    said("nas-a", "one", "stop")
    said("nas-a", "three", "start")
    with cast.staff("collector", frozenset()) as ctx:
        kept = ctx.db.scalars(select(AccessSession)).all()
    assert len(kept) == 3, "a number used again is not a new session"


def _server(path: Path, login: str, number: str, minutes: int) -> sa.Engine:
    """A sign-in server's own tables with one running session."""
    engine = sa.create_engine(f"sqlite:///{path}")
    now = datetime.now(UTC).replace(tzinfo=None)
    with engine.begin() as connection:
        for statement in _SIGN_IN_TABLES:
            connection.execute(sa.text(statement))
        connection.execute(
            sa.text(
                "INSERT INTO radacct VALUES (1, :number, :unique, :login, "
                "'192.0.2.1', :began, :at, NULL, :seconds, 10, 20, NULL)"
            ),
            {
                "number": number,
                "unique": f"{path.stem}-{number}",
                "login": login,
                "began": (now - timedelta(minutes=minutes + 1)).isoformat(
                    sep=" ", timespec="microseconds"
                ),
                "at": (now - timedelta(minutes=1)).isoformat(
                    sep=" ", timespec="microseconds"
                ),
                "seconds": minutes * 60,
            },
        )
    return engine


@pytest.mark.journey("J28")
def test_two_sign_in_servers_keep_their_sessions_apart(
    cast: Cast,
    app_key: None,  # noqa: F811
    own_address: None,  # noqa: F811
    tmp_path: Path,
) -> None:
    held = Held()
    number = f"s-{held.run[:8]}"
    servers = {
        "sqlite:///first.db": _server(tmp_path / "first.db", "one", number, 10),
        "sqlite:///second.db": _server(tmp_path / "second.db", "two", number, 30),
    }
    registry = ConnectorRegistry(
        (
            FreeRadiusConnector(
                db_factory=lambda config, secrets: SqlAlchemyRadiusDb(
                    servers[str(secrets["freeradius_dsn"])]
                )
            ),
        )
    )
    connector_source.install_connector_source(lambda: registry)
    try:
        with browsers(cast) as another:
            office = another()
            signs_in(cast, held, office, f"connector admin {held.run[:12]}", "admin")
            for place, dsn in enumerate(servers, start=1):
                _connected(cast, office, f"Walk server {place} {number}", dsn)
            cast.run_job("integration", "engine_tick")
            assert run_queued(cast, "integration:poll", "intg.poll:%"), "not read"
    finally:
        connector_source.install_connector_source(None)
    with cast.staff("collector", frozenset()) as ctx:
        kept = sorted(
            ctx.db.scalars(
                select(AccessSession).where(AccessSession.session_ref == number)
            ),
            key=lambda row: row.subject_ref,
        )
        assert [row.subject_ref for row in kept] == ["one", "two"]
        connections = {row.connection_ref for row in kept}
        assert len(connections) == 2 and None not in connections
        # each with its own start: ten and thirty minutes before its report
        apart = kept[0].started_at - kept[1].started_at
        assert timedelta(minutes=19) < apart < timedelta(minutes=21)


def _connected(cast: Cast, office, name: str, dsn: str) -> None:  # type: ignore[no-untyped-def]
    """Added on the connection pages, tested, turned on, sessions switched on."""
    new = office.open("/admin/connections/new?kind=freeradius")
    made = office.send(
        new,
        "/admin/connections/new",
        kind="freeradius",
        name=name,
        p_freeradius_dsn=dsn,
        p_row_key="made-up-row-key-made-up-row-key",
    )
    assert made.status_code == 303, "the connection was not added"
    address = made.headers["location"]
    tried = office.send(office.open(address), f"{address}/test", activate="on")
    assert tried.status_code == 303, "the test was not asked for"
    assert run_queued(cast, "integration:connection_test", "connection_test:%")
    page = office.open(address)
    assert f'action="{address}/pause"' in page.text, "not turned on"
    drawn = re.search(rf'name="{_FLOW}__version" value="([^"]+)"', page.text)
    assert drawn, "the page offers no sessions flow"
    saved = office.send(
        page,
        f"{address}/flows/{_FLOW}",
        **{
            f"{_FLOW}__version": drawn.group(1),
            f"{_FLOW}__enabled": "on",
            f"{_FLOW}__interval_seconds": "0",
            f"{_FLOW}__batch_limit": "50",
            f"{_FLOW}__max_retry_wait_seconds": "900",
            f"{_FLOW}__max_lag_minutes": "15",
        },
    )
    assert saved.status_code == 303, "the flow was not switched on"
