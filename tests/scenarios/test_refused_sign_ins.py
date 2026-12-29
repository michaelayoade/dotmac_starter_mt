"""The network operator reads who was refused by the sign-in server. The login
is made on its page, the sign-in server's connection and its flow are the
pages'. Stood in: the server's own database, under the real connector. Written
new, not run.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from dotmac_connector_freeradius.database import SqlAlchemyRadiusDb
from dotmac_connector_freeradius.plugin import FreeRadiusConnector
from dotmac_integration import ConnectorRegistry, connector_source
from dotmac_integration.execution import payload_digest
from dotmac_integration.models import TenantInboxReceipt, TenantPollingCheckpoint
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_access.contracts import UNKNOWN_LOGIN
from dotmac_network_access.models import AccessLogin, AuthenticationObservation

from tests.scenarios.browser import browsers, said
from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast
from tests.scenarios.queued import queues_a_run
from tests.scenarios.staff_browser import signs_in
from tests.scenarios.test_customer_device import app_key  # noqa: F401
from tests.scenarios.test_device_through_the_acs import own_address  # noqa: F401
from tests.scenarios.test_ip_addresses import _SIGN_IN_TABLES

OPERATOR = ("network operator", "network_operator")
_FLOW = "radius_sessions"
_LIST = "/admin/records/access_session_refused"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@contextmanager
def _sign_in_server(cast: Cast, held: Held, engine: sa.Engine) -> Iterator[Any]:
    """An administrator adds the connection, tests it, turns it on and switches
    the sessions flow on. Yields one read, as the minute job and worker make it."""
    server = SqlAlchemyRadiusDb(engine)
    registry = ConnectorRegistry(
        (FreeRadiusConnector(db_factory=lambda config, secrets: server),)
    )
    connector_source.install_connector_source(lambda: registry)
    try:
        with browsers(cast) as another:
            office = another()
            signs_in(cast, held, office, f"connector admin {held.run[:12]}", "admin")
            new = office.open("/admin/connections/new?kind=freeradius")
            made = office.send(
                new,
                "/admin/connections/new",
                kind="freeradius",
                name=f"Walk sign-in server {held.run[:8]}",
                p_freeradius_dsn="sqlite:///made-up.db",
                p_row_key="made-up-row-key-made-up-row-key",
            )
            assert made.status_code == 303, "the connection was not added"
            address = made.headers["location"]
            with queues_a_run(cast, "integration:connection_test", "connection_test:%"):
                tried = office.send(
                    office.open(address), f"{address}/test", activate="on"
                )
                assert tried.status_code == 303, "the test was not asked for"
            page = office.open(address)
            assert f'{address}/pause"' in page.text, "not turned on"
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

            def read(outcome: str = "read") -> None:
                with queues_a_run(
                    cast, "integration:poll", "intg.poll:%", outcome=outcome
                ):
                    cast.run_job("integration", "engine_tick")

            yield read
    finally:
        connector_source.install_connector_source(None)


def _server_rows(tmp_path: Path, *attempts: tuple[str, str]) -> sa.Engine:
    """The sign-in server's own tables with these attempts, a minute ago."""
    engine = sa.create_engine(f"sqlite:///{tmp_path}/radius.db")
    before = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1)
    with engine.begin() as connection:
        for statement in _SIGN_IN_TABLES:
            connection.execute(sa.text(statement))
        for number, (name, reply) in enumerate(attempts, start=1):
            connection.execute(
                sa.text(
                    "INSERT INTO radpostauth VALUES "
                    "(:id, :username, :reply, :authdate, '192.0.2.1')"
                ),
                {
                    "id": number,
                    "username": name,
                    "reply": reply,
                    "authdate": before.isoformat(sep=" ", timespec="microseconds"),
                },
            )
    return engine


def _login(cast: Cast, held: Held, name: str, username: str) -> None:
    """A login, made on its page."""
    with cast.acting(*OPERATOR) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:{name}",
            name,
            "access_login",
            given={
                "service_ref": f"walk-{held.run}-{name}",
                "username": username,
                "kind": "login",
                "hardware_address": "",
            },
        )


@pytest.mark.journey("J28")
@pytest.mark.usefixtures("app_key", "own_address")
def test_a_refused_sign_in_is_read_without_what_was_typed(
    cast: Cast, tmp_path: Path
) -> None:
    held = Held()
    login = f"walk-{held.run[:8]}@made-up"
    typed = f"typed-{held.run[:12]}"
    let_in = f"let-in-{held.run[:8]}"
    _login(cast, held, "login", login)

    engine = _server_rows(
        tmp_path,
        (login, "Access-Reject"),
        (typed, "Access-Reject"),
        (let_in, "Access-Accept"),
    )

    with _sign_in_server(cast, held, engine) as read:
        read()
        with browsers(cast) as another:
            office = another()
            signs_in(cast, held, office, "operator screen", "network_operator")
            page = office.open(_LIST)
            assert said(page, login), "a known login is not named"
            assert said(page, UNKNOWN_LOGIN), "the other refusal is not listed"
            assert said(page, "192.0.2.1"), "where is not said"
            assert not said(page, typed), "what was typed is shown"
            assert not said(page, let_in), "an accepted sign-in is listed"
            found = office.open(f"{_LIST}?q={typed}")
            assert not said(found, UNKNOWN_LOGIN), "what was typed finds its row"
            agent = another()
            signs_in(cast, held, agent, "agent", "agent")
            assert agent.client.get(_LIST).status_code in (403, 404), (
                "a role without the right reads it"
            )


def _receipts(cast: Cast) -> list[TenantInboxReceipt]:
    """A case, not a walk: what the integrator stored."""
    with cast.staff("reading what is stored", frozenset()) as ctx:
        return list(
            ctx.db.scalars(
                sa.select(TenantInboxReceipt)
                .where(TenantInboxReceipt.tenant_id == ctx.tenant_id)
                .order_by(TenantInboxReceipt.provider_event_id)
            )
        )


def _read_again(cast: Cast) -> None:
    """The position set back beside the pages, so the same rows come again."""
    with cast.staff("reading again", frozenset()) as ctx:
        ctx.db.execute(
            sa.update(TenantPollingCheckpoint)
            .where(TenantPollingCheckpoint.tenant_id == ctx.tenant_id)
            .values(cursor_json=None, next_attempt_at=ctx.now)
        )


@pytest.mark.usefixtures("app_key", "own_address")
def test_a_typed_name_is_in_nothing_stored(cast: Cast, tmp_path: Path) -> None:
    held = Held()
    login = f"walk-{held.run[:8]}@made-up"
    later = f"typed-{held.run[:12]}"
    _login(cast, held, "login", login)
    engine = _server_rows(tmp_path, (login, "Access-Reject"), (later, "Access-Reject"))
    with _sign_in_server(cast, held, engine) as read:
        read()
        known, unknown = _receipts(cast)
        assert known.payload_json["subject_ref"] == login, "a login's name is lost"
        assert later not in str(unknown.payload_json)
        assert unknown.payload_json["subject_ref"] == UNKNOWN_LOGIN
        # the digest is made without the name and the sender's digest of it
        assert unknown.payload_digest == payload_digest(
            {
                name: value
                for name, value in unknown.payload_json.items()
                if name not in ("subject_ref", "fingerprint")
            }
        )
        with cast.staff("reading what is stored", frozenset()) as ctx:
            seen = ctx.db.scalars(
                sa.select(AuthenticationObservation).where(
                    AuthenticationObservation.tenant_id == ctx.tenant_id
                )
            ).all()
            assert not [
                row for row in seen if later in f"{row.subject_ref} {row.fingerprint}"
            ]

        # the login is made afterwards, ended at once, and the rows come again
        _login(cast, held, "later", later)
        with cast.staff("ending it", frozenset()) as ctx:
            ctx.db.execute(
                sa.update(AccessLogin)
                .where(AccessLogin.username == later)
                .values(retired_at=ctx.now)
            )
        _read_again(cast)
        read()
        again = _receipts(cast)
        assert [row.id for row in again] == [known.id, unknown.id]
        assert again[1].payload_json["subject_ref"] == UNKNOWN_LOGIN

        # another outcome under the same number is another record: refused
        with engine.begin() as connection:
            connection.execute(
                sa.text("UPDATE radpostauth SET reply = 'Access-Accept' WHERE id = 2")
            )
        _read_again(cast)
        read("failed:contract_violated")
        assert _receipts(cast)[1].payload_json["outcome"] == "rejected"
        with cast.staff("reading what is stored", frozenset()) as ctx:
            tried = ctx.db.scalars(
                sa.select(TenantPollingCheckpoint.attempt_count).where(
                    TenantPollingCheckpoint.tenant_id == ctx.tenant_id
                )
            ).all()
        assert any(tried), "the other record was taken"
