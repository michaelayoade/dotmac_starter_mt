"""An e-mail is followed: queued, handed to the mail server, and later reported
as undeliverable to the mailbox bounces come back to. The message then shows as
failed and the address is not written to again.

The connectors are the real SMTP and bounce ones. The mail server's answer and
the mailbox are made up here; nothing is contacted. What the job runner would
run is run here. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from uuid import UUID, uuid4

import dotmac_kernel.settings_crypto as sc
import pytest
from dotmac_connector_smtp import bounces
from dotmac_connector_smtp.bounces import BounceConnector
from dotmac_connector_smtp.plugin import SEND_CAPABILITY, SmtpConnector
from dotmac_connector_smtp.provider import SendResult
from dotmac_integration import (
    connections,
    connector_source,
    engine_context,
    lifecycle,
    messages,
    tasks,
)
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.planes import bindings, checkpoints, deliveries
from dotmac_integration.task_args import PollArgs, SendArgs
from dotmac_kernel import consent
from dotmac_kernel.delivery_dispatch import (
    CommunicationDispatch,
    create_dispatch,
)
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP
from tests.test_integration_organisation_pg import _activate, _key

FROM = "example.net"
MAILBOX = "bounces@example.net"
_WORD = "made-up-" + "value"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    key = _key("ak-walk")  # a made-up app key, to seal the passwords
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield made
    sc.clear_app_keys()
    made.close()


class _Server:
    """The mail server's side: takes every message."""

    def __init__(self) -> None:
        self.taken: list[str] = []

    def send(self, message, **_):  # type: ignore[no-untyped-def]
        self.taken.append(message.address)
        return SendResult("accepted", "250", None, payload_sent=True)


class _Mailbox:
    """The bounce mailbox, holding one report of the message ``sent``."""

    sent = ""

    def __init__(self, host: str, address: str) -> None:
        pass

    def login(self, user: str, password: str) -> None:
        assert password == _WORD

    def select(self, folder: str, readonly: bool) -> tuple[str, list[bytes]]:
        assert readonly, "the mailbox is opened to be changed"
        return "OK", [b"1"]

    def response(self, name: str) -> tuple[str, list[bytes]]:
        return name, [b"1"]

    def uid(self, command: str, *args: str) -> tuple[str, list[object]]:
        if command == "SEARCH":
            return "OK", [b"7"]
        return "OK", [(b"7", _report(self.sent))]

    def logout(self) -> None:
        pass


def _report(message_id: str) -> bytes:
    return "\r\n".join(
        (
            "MIME-Version: 1.0",
            'Content-Type: multipart/report; report-type=delivery-status; boundary="b"',
            "",
            "--b",
            "Content-Type: message/delivery-status",
            "",
            "Reporting-MTA: dns; mail.example.net",
            "",
            "Final-Recipient: rfc822; gone@example.com",
            "Action: failed",
            "Status: 5.1.1",
            "",
            "--b",
            "Content-Type: text/rfc822-headers",
            "",
            f"Message-ID: {message_id}",
            "",
            "--b--",
            "",
        )
    ).encode()


@pytest.mark.journey("J60")
def test_an_email_is_followed_to_its_bounce(cast: Cast) -> None:
    held = Held()
    server = _Server()
    registry = ConnectorRegistry(
        (SmtpConnector(transport=server), BounceConnector())  # type: ignore[arg-type]
    )

    def installed() -> ConnectorRegistry:
        return registry

    connector_source.install_connector_source(installed)
    try:
        with (
            planted(tasks, "discover", installed),
            planted(connector_source, "discover", installed),
            planted(bounces, "_Imap", _Mailbox),
        ):
            _walk(cast, held, registry, server)
    finally:
        connector_source.install_connector_source(None)


def _connect(ctx, registry, connector, capability, given, passwords, reaches="real"):  # type: ignore[no-untyped-def]
    connection = connections.save(
        ctx.db,
        tenant_id=ctx.tenant_id,
        registry=registry,
        connection_id=None,
        connector_key=connector,
        # a walk file's tests share one company: a name is used once
        name=f"Made-up {connector} {uuid4().hex[:8]}",
        given=given,
        allowed_range="192.0.2.25/32",
        passwords=passwords,
        actor_party_id=UUID(ctx.actor_id),
        reaches=reaches
        if connections.asks_reaches(registry.plugin(connector).manifest)
        else "",
    )
    lifecycle.enable(ctx.db, connection, registry=registry, actor=ctx.actor_id)
    bound = bindings(ctx.tenant_id)
    row = ctx.db.scalars(
        select(bound).where(
            bound.installation_id == connection.id,
            bound.capability_id == capability,
        )
    ).one()
    lifecycle.set_binding_enabled(
        ctx.db,
        connection,
        row,
        registry=registry,
        enabled=True,
        actor=ctx.actor_id,
    )
    connections.ready_lists(ctx.db, connection, registry=registry, started=True)
    return connection, row


def _walk(cast: Cast, held: Held, registry: ConnectorRegistry, server: _Server) -> None:
    sessions = SimpleNamespace(
        transaction=lambda: tenant_session(cast.engine, cast.organisation)
    )
    context = SimpleNamespace(tenant_id=cast.organisation)
    address = f"gone-{held.run[:8]}@example.com"

    with cast.staff("setup", SETUP) as ctx:
        sender, _ = _connect(
            ctx,
            registry,
            "smtp",
            SEND_CAPABILITY,
            {
                "host": "mail.example.net",
                "address": "192.0.2.25",
                "port": "587",
                "username": "mailer",
                "from_address": f"office@{FROM}",
            },
            {"smtp_password": _WORD},
        )
        messages.set_used_for(
            ctx.db, sender, kinds=[], rest=True, actor_party_id=UUID(ctx.actor_id)
        )
        _, reading = _connect(
            ctx,
            registry,
            "mail_bounces",
            bounces.CAPABILITY,
            {
                "host": "mail.example.net",
                "address": "192.0.2.25",
                "port": "993",
                "username": MAILBOX,
            },
            {bounces.PASSWORD: _WORD},
        )
        dispatch = create_dispatch(
            ctx.db,
            ctx.tenant_id,
            idempotency_key=f"walk:{held.run}",
            on_conflict="raise_if_different",
            channel="email",
            category="transactional",
            address=address,
            subject="Your statement",
            text="It is ready.",
            template_provenance="walk",
        ).dispatch_id
        lists = checkpoints(ctx.tenant_id)
        reports = ctx.db.scalars(
            select(lists.id).where(lists.capability_binding_id == reading.id)
        ).one()

    def status(ctx) -> str:  # type: ignore[no-untyped-def]
        return str(
            ctx.db.scalars(
                select(CommunicationDispatch.status).where(
                    CommunicationDispatch.tenant_id == ctx.tenant_id,
                    CommunicationDispatch.dispatch_id == dispatch,
                )
            ).one()
        )

    # the queued message is handed to the connection, then sent
    with cast.staff("setup", SETUP) as ctx:
        messages.hand_over(
            SimpleNamespace(
                tenant_id=ctx.tenant_id, payload={"dispatch_id": str(dispatch)}
            ),
            ctx.db,
        )
        sent = deliveries(ctx.tenant_id)
        delivery = ctx.db.scalars(
            select(sent.id).where(sent.event_type == messages.MESSAGE_EVENT)
        ).one()
    with engine_context.running_in_task():
        result = tasks.send(sessions, SendArgs(delivery_id=delivery), context)
    assert result["outcome"] == "delivered", result
    assert server.taken == [address]
    with cast.staff("setup", SETUP) as ctx:
        accepted = status(ctx)

    # days later the mailbox says it could not be delivered
    _Mailbox.sent = f"<{dispatch}@{FROM}>"
    with engine_context.running_in_task():
        said = tasks.poll(sessions, PollArgs(checkpoint_id=reports), context)
    assert (said["outcome"], said["set_aside"]) == ("read", 0), said
    with cast.staff("setup", SETUP) as ctx:
        messages.apply_reports(ctx.db, tenant_id=ctx.tenant_id)
    with cast.staff("setup", SETUP) as ctx:
        assert status(ctx) != accepted, f"still {accepted} after the bounce"
        assert consent.suppression_reason(
            ctx.db,
            ctx.tenant_id,
            channel="email",
            address=address,
            category="transactional",
        ), "the address is still written to"
