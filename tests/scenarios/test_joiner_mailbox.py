"""Somebody new gets a work mailbox: asked at hiring by the HR officer, made on
the mail server through its connection, the first password chosen on the page
the mailed link and code open, and the box suspended after their access has
ended. The mail server is a stand-in under the real Mailcow connector, the one
the letters go to under the real e-mail connector. Written new, not run.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import pytest
from dotmac_connector_mailcow.plugin import API_KEY, CAPABILITY_ID, MailcowPlugin
from dotmac_integration import (
    NetworkTarget,
    add_binding,
    checks,
    create_draft,
    enable,
    operations_of,
    put_config_revision,
    put_connector_secret,
    set_binding_enabled,
    tasks,
)
from dotmac_integration.task_args import ProvisionArgs
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people import mailbox_link
from dotmac_people.models import WorkMailbox
from dotmac_people.service import LEFT
from dotmac_people.settings import FINAL_PAPERS_ADDRESS
from sqlalchemy import select

from tests.scenarios.browser import browsers, said
from tests.scenarios.hired_staff import HR_OFFICER
from tests.scenarios.journey import Held, act, make
from tests.scenarios.outgoing_mail import MailServer, mail_server
from tests.scenarios.people import Cast, reached_at
from tests.scenarios.portal_link import opens_question

_PASSWORD = "made-up words 12"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


class _MailServer:
    def __init__(self) -> None:
        self.boxes: dict[str, dict[str, Any]] = {}
        self.asked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1")
        self.asked.append(path)
        if path == "/get/alias/all":
            return httpx.Response(200, json=[])
        if path.startswith("/get/mailbox/"):
            return httpx.Response(
                200, json=self.boxes.get(path.rsplit("/", 1)[1]) or {}
            )
        body = json.loads(request.content)
        if path == "/add/mailbox":
            address = f"{body['local_part']}@{body['domain']}"
            self.boxes[address] = {
                "username": address,
                "active_int": 1,
                "tags": body["tags"],
            }
        else:
            for address in body["items"]:
                if "password" in body["attr"]:
                    self.boxes[address]["password"] = body["attr"]["password"]
                if "active" in body["attr"]:
                    self.boxes[address]["active_int"] = int(body["attr"]["active"])
        return httpx.Response(200, json=[{"type": "success"}])


@contextmanager
def _connected(cast: Cast, mail: MailServer) -> Iterator[Callable[..., None]]:
    """A connection to the mailbox server, beside the e-mail one. Yields one
    turn of the mailbox job and of the integrator's worker; ``meanwhile``: what
    happens while the request waits for the worker."""
    registry = mail.registry

    def session():  # type: ignore[no-untyped-def]
        return tenant_session(cast.engine, cast.organisation)

    with session() as db:
        connection = create_draft(
            db,
            registry=registry,
            connector_key="mailcow",
            name="Made-up mail server",
            tenant_id=cast.organisation,
        )
        targets = (NetworkTarget("192.0.2.0/24", "tcp", 443, 443),)
        put_connector_secret(
            db, connection, "mail-key", "made-up-key", network_targets=targets
        )
        binding = add_binding(
            db, connection, registry=registry, capability_id=CAPABILITY_ID
        )
        put_config_revision(
            db,
            connection,
            registry=registry,
            config={
                "server": "https://mail.example.test",
                "domain": "example.test",
                "quota_mb": 1024,
            },
            secret_refs={API_KEY: "mail-key"},
            network_targets=targets,
        )
        secrets = {API_KEY: "made-up-key"}
        enable(db, connection, registry=registry, secrets=secrets)
        set_binding_enabled(db, connection, binding, registry=registry, enabled=True)
        checks.set_answers(
            db,
            connection,
            offered=[CAPABILITY_ID],
            chosen=[CAPABILITY_ID],
            actor_party_id=cast.person("first administrator"),
        )

    def turn(meanwhile: Callable[[], None] | None = None) -> None:
        def follow() -> None:
            cast.run_job(
                "people_mailbox",
                "people_mailbox.follow",
                jobs=mailbox_link.module.jobs,
            )

        follow()
        sessions = SimpleNamespace(transaction=session)
        context = SimpleNamespace(tenant_id=cast.organisation)
        with session() as db:
            waiting = [
                UUID(ref)
                for row in db.scalars(select(WorkMailbox))
                for ref in (row.operation_ref, row.link_ref)
                if ref
            ]
        if meanwhile is not None:
            meanwhile()
        for operation_id in waiting:
            # a task does one unit: the plan is checked, then the change is made
            args = ProvisionArgs(operation_id=operation_id)
            if tasks.provision(sessions, args, context)["outcome"] == "applying":
                tasks.provision(sessions, args, context)
        follow()

    yield turn


def _row(cast: Cast, employee_id: str) -> WorkMailbox:
    with tenant_session(cast.engine, cast.organisation) as db:
        row = db.scalar(
            select(WorkMailbox).where(WorkMailbox.employee_id == UUID(employee_id))
        )
        assert row is not None
        db.expunge(row)
        return row


def _switch(cast: Cast, on: bool) -> None:
    with tenant_session(cast.engine, cast.organisation) as db:
        make_them = mailbox_link.MAKE
        upsert_by_key(
            db, make_them.domain, make_them.key, on, tenant_id=cast.organisation
        )


def _hired(cast: Cast, held: Held, key: str, person: UUID) -> tuple[str, str, str]:
    """Hired today by the HR officer: the staff record, their private address and
    the day."""
    with cast.acting(*HR_OFFICER) as ctx:
        day = ctx.now.date().isoformat()
        private = reached_at(ctx, person)
        make(
            ctx,
            held,
            f"{key}:employee",
            "employee",
            "employee",
            given={
                "contact": private,
                "use_them": "on",
                "joined_on": day,
            },
        )
    return held.ids["employee"], private, day


@pytest.mark.journey("E46")
def test_the_mail_server_is_asked_only_while_the_switch_is_on(
    cast: Cast,
    database: dict[str, str],
) -> None:
    """D-2614. Off: nothing is queued and the server hears nothing. Turned off while
    a request waits: that request is closed and never sent. On again: it is asked
    anew, by itself. Off: a leaver's box is suspended all the same."""
    held = Held()
    server = _MailServer()
    plugin = MailcowPlugin(transport=httpx.MockTransport(server))
    person = cast.person("switched joiner")

    def operations() -> list[tuple[str, str]]:
        table = operations_of(cast.organisation)
        with tenant_session(cast.engine, cast.organisation) as db:
            return [
                (row.state, row.cancel_reason or "")
                for row in db.scalars(select(table).order_by(table.created_at))
            ]

    with (
        mail_server(cast, database, also=(plugin,)) as mail,
        _connected(cast, mail) as turn,
    ):
        _switch(cast, True)
        employee_id, _, _ = _hired(cast, held, f"walk:{held.run}", person)
        server.asked.clear()

        _switch(cast, False)
        turn()
        row = _row(cast, employee_id)
        assert (row.state, row.said) == ("asked", "switched_off")
        # asked of the integrator past the job, it is refused there too
        with (
            pytest.raises(ValueError, match="ProvisionUnavailable"),
            tenant_session(cast.engine, cast.organisation) as db,
        ):
            mailbox_link._send(db, row, "Made-up mail server", "make", name="Made Up")
        assert operations() == [] and server.asked == []

        _switch(cast, True)
        turn(meanwhile=lambda: _switch(cast, False))
        row = _row(cast, employee_id)
        assert (row.state, row.said) == ("asked", "switched_off")
        assert operations() == [("cancelled", mailbox_link.OFF)]
        assert server.asked == [] and server.boxes == {}

        _switch(cast, True)
        turn()
        row = _row(cast, employee_id)
        assert row.state == "made", (row.state, row.said)
        assert server.boxes[row.address]["active_int"] == 1
        # the closed one stays closed: a second request made the box
        assert [state for state, _ in operations()] == ["cancelled", "succeeded"]

        _switch(cast, False)
        with tenant_session(cast.engine, cast.organisation) as db:
            mailbox_link.heard_left(
                SimpleNamespace(
                    tenant_id=cast.organisation, payload={"employee_id": employee_id}
                ),
                db,
            )
        turn()
        assert _row(cast, employee_id).state == "closed"
        assert server.boxes[row.address]["active_int"] == 0


@pytest.mark.journey("E46")
def test_a_joiners_mailbox_is_made_and_closed_with_their_access(
    cast: Cast,
    database: dict[str, str],
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    person = cast.person("second joiner")
    server = _MailServer()
    plugin = MailcowPlugin(transport=httpx.MockTransport(server))
    with (
        mail_server(cast, database, also=(plugin,)) as mail,
        _connected(cast, mail) as turn,
        browsers(cast) as another,
    ):
        with tenant_session(cast.engine, cast.organisation) as db:
            upsert_by_key(
                db,
                FINAL_PAPERS_ADDRESS.domain,
                FINAL_PAPERS_ADDRESS.key,
                "https://staff.example.test",
                tenant_id=cast.organisation,
            )
        _switch(cast, True)
        employee_id, private, day = _hired(cast, held, key, person)
        assert _row(cast, employee_id).state == "asked"

        turn()  # asked of the server, and answered
        row = _row(cast, employee_id)
        assert row.state == "made", (row.state, row.said)
        assert server.boxes[row.address]["tags"] == [f"dotmac-{row.id.hex}"]

        turn()  # the link for the first password goes to the private address
        assert _row(cast, employee_id).link == "link_sent"
        assert "password" not in server.boxes[row.address]
        # their private address alone gets the link, and then the code
        theirs = another()
        page = opens_question(theirs, mail, private, "")
        done = theirs.send(page, "/link/act", password=_PASSWORD, again=_PASSWORD)
        assert said(done, "Your password is being set."), "no password was taken"
        assert said(theirs.open("/link/open"), "This link is no longer open.")
        turn()
        assert _row(cast, employee_id).link == "set"
        assert server.boxes[row.address]["password"] == _PASSWORD

        with cast.acting("hr manager", "hr_manager") as ctx:
            act(
                ctx,
                held,
                f"{key}:end",
                "employee",
                "employee",
                "end_employment",
                values={
                    "last_day": day,
                    "how": "resigned",
                    "why": "Moving away",
                    "close_now": "true",
                },
            )
        with tenant_session(cast.engine, cast.organisation) as db:
            told = db.scalars(
                select(OutboxEvent).where(
                    OutboxEvent.tenant_id == cast.organisation,
                    OutboxEvent.event_type == LEFT,
                )
            ).one()
            mailbox_link.heard_left(
                SimpleNamespace(
                    tenant_id=cast.organisation, payload=dict(told.payload)
                ),
                db,
            )
        turn()
        assert _row(cast, employee_id).state == "closed"
        assert server.boxes[row.address]["active_int"] == 0
