"""A made-up mail server for walks: the application's own e-mail connector,
connected on its page, hands what is queued to a server that keeps it. Nothing
is contacted. What the job runner would run is run here. Written new, not run.

With ``reports`` the server is one whose provider calls in about what became of
a message: the provider is made up too, and stands where it would, at the
address the connection's page gave, signing with the connection's secret.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace
from urllib.parse import urlencode
from uuid import UUID

from dotmac_connector_smtp.bounces import BounceConnector
from dotmac_connector_smtp.plugin import SEND_CAPABILITY, SmtpConnector
from dotmac_connector_smtp.provider import SendResult
from dotmac_connector_smtp.zeptomail import BINDING as REPORT_KEY
from dotmac_connector_smtp.zeptomail import CAPABILITY as REPORTS
from dotmac_connector_smtp.zeptomail import PLUGIN as ZEPTOMAIL
from dotmac_integration import (
    connections,
    connector_source,
    engine_context,
    held_calls,
    messages,
    tasks,
)
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.ingress import EndpointAddress
from dotmac_integration.planes import deliveries
from dotmac_integration.spi import IngressRequest
from dotmac_integration.task_args import ReceiveArgs, SendArgs
from dotmac_kernel.delivery_dispatch import CommunicationDispatch
from dotmac_kernel.delivery_models import DISPATCH_PENDING
from dotmac_kernel.delivery_providers import AttachmentRef
from dotmac_kernel.testing.commands import planted, tenant_session
from sqlalchemy import select

from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP
from tests.scenarios.test_email_delivery import FROM, _connect
from tests.scenarios.test_online_payment import _connect as _connect_calls

_WORD = "made-up-" + "value"
_SIGNING = "made-up-" + "report-key"
_HOST = "mail.example.net"


@dataclass(frozen=True)
class Letter:
    address: str
    subject: str
    text: str
    #: Our own id of the message, which the provider's report names.
    reference: str = ""
    #: ``(file name, bytes)`` of everything attached.
    files: tuple[tuple[str, bytes], ...] = ()


def _no_file(ref: AttachmentRef) -> bytes:
    raise AssertionError(f"no bytes came for {ref.filename}")


class _Keeps:
    def __init__(self) -> None:
        self.taken: list[Letter] = []
        #: Addresses the server refuses once, as for a full mailbox (550).
        self.refuses: set[str] = set()
        #: The connector hands its copy of this server the bytes of the files.
        self._resolver: Callable[[AttachmentRef], bytes] = _no_file

    def send(self, message, **_):  # type: ignore[no-untyped-def]
        if message.address in self.refuses:
            self.refuses.remove(message.address)
            return SendResult("rejected", "550", None, payload_sent=False)
        said = message.text or message.html or ""
        self.taken.append(
            Letter(
                message.address,
                message.subject or "",
                said,
                str(message.dispatch_id),
                # the bytes, as the application's own resolver gives them
                tuple((a.filename, self._resolver(a)) for a in message.attachments),
            )
        )
        return SendResult("accepted", "250", None, payload_sent=True)


class MailServer:
    def __init__(
        self,
        cast: Cast,
        server: _Keeps,
        registry: ConnectorRegistry,
        connection: UUID,
    ) -> None:
        self._cast = cast
        self._server = server
        #: The connectors there are, and the e-mail connection as a page's
        #: list of channels names it.
        self.registry = registry
        self.connection = connection
        #: Where the provider calls; "" where no reports were connected.
        self.address = ""

    def _sessions(self) -> SimpleNamespace:
        cast = self._cast
        return SimpleNamespace(
            transaction=lambda: tenant_session(cast.engine, cast.organisation)
        )

    def says(self, event: str, reference: str, *, key: str = _SIGNING) -> int:
        """The provider calls in about one message; the answer's status code."""
        data = json.dumps(
            {
                "event_name": event,
                "event_message": {"email_info": {"client_reference": reference}},
            }
        )
        at = int(datetime.now(UTC).timestamp() * 1000)
        signed = base64.b64encode(
            hmac.new(key.encode(), data.encode(), hashlib.sha256).digest()
        ).decode()
        outcome = held_calls.hold_call(
            self._sessions().transaction,
            endpoint=EndpointAddress(self.address),
            request=IngressRequest(
                raw_body=urlencode({"eventData": data}).encode(),
                headers={
                    "producer-signature": (f"ts={at};s={signed};s-algorithm=HmacSHA256")
                },
                params={},
            ),
            registry=connector_source.connector_registry(),
            tenant_id=self._cast.organisation,
        )
        return outcome.status_code

    def heard(self) -> dict[str, object]:
        """The job that checks the waiting calls and applies what they say."""
        context = SimpleNamespace(tenant_id=self._cast.organisation)
        with engine_context.running_in_task():
            return tasks.receive_callbacks(self._sessions(), ReceiveArgs(), context)

    def refuse(self, address: str) -> None:
        """The next message to ``address`` is refused by the server."""
        self._server.refuses.add(address)

    def deliver(self, channel: str = "email", refused: int = 0) -> list[Letter]:
        """Send everything queued on ``channel``; returns the e-mail that
        arrived in this go. ``refused``: how many the far end turns down."""
        cast = self._cast
        before = len(self._server.taken)
        with cast.staff("setup", SETUP) as ctx:
            waiting = list(
                ctx.db.scalars(
                    select(CommunicationDispatch.dispatch_id)
                    .where(
                        CommunicationDispatch.tenant_id == ctx.tenant_id,
                        CommunicationDispatch.channel == channel,
                        CommunicationDispatch.status == DISPATCH_PENDING,
                    )
                    .order_by(CommunicationDispatch.created_at)
                )
            )
        sessions = self._sessions()
        task = SimpleNamespace(tenant_id=cast.organisation)
        turned_down = 0
        for dispatch in waiting:
            with cast.staff("setup", SETUP) as ctx:
                sent = deliveries(ctx.tenant_id)
                had = set(ctx.db.scalars(select(sent.id)))
                messages.hand_over(
                    SimpleNamespace(
                        tenant_id=ctx.tenant_id,
                        payload={"dispatch_id": str(dispatch)},
                    ),
                    ctx.db,
                )
                new = set(ctx.db.scalars(select(sent.id))) - had
            # none where the message is no longer to go (suppressed, stale)
            for delivery in new:
                with engine_context.running_in_task():
                    result = tasks.send(sessions, SendArgs(delivery_id=delivery), task)
                turned_down += result["outcome"] != "delivered"
        assert turned_down == refused, f"{turned_down} not delivered"
        return self._server.taken[before:]


#: The casts whose mail server is connected now.
_CONNECTED: set[int] = set()


@contextmanager
def mail_server(
    cast: Cast,
    database: dict[str, str],
    also: tuple[object, ...] = (),
    *,
    reports: bool = False,
    reaches: str = "real",
) -> Iterator[MailServer]:
    """The company's e-mail connected to the made-up server, for the block.
    ``also``: further connectors the walk may connect. ``reaches``: what the
    person connecting says of the server; a walk that charges says "test"."""
    assert (
        id(cast) not in _CONNECTED
    ), "the mail server is connected already: it isn't entered twice"
    server = _Keeps()
    registry = ConnectorRegistry(
        (
            SmtpConnector(transport=server),  # type: ignore[arg-type]
            BounceConnector(),
            ZEPTOMAIL,
            *also,
        )
    )

    def installed() -> ConnectorRegistry:
        return registry

    _CONNECTED.add(id(cast))
    try:
        with (
            cast.app_key(),  # to seal the password
            planted(tasks, "discover", installed),
            planted(connector_source, "discover", installed),
        ):
            connector_source.install_connector_source(installed)
            with cast.staff("setup", SETUP) as ctx:
                sender, _ = _connect(
                    ctx,
                    registry,
                    "smtp",
                    SEND_CAPABILITY,
                    {
                        "host": _HOST,
                        "address": "192.0.2.25",
                        "port": "587",
                        "username": "mailer",
                        "from_address": f"office@{FROM}",
                        "reference_header": "X-TM-CLIENT-REF" if reports else "",
                    },
                    {"smtp_password": _WORD},
                    reaches=reaches,
                )
                messages.set_used_for(
                    ctx.db,
                    sender,
                    kinds=[],
                    rest=True,
                    actor_party_id=UUID(ctx.actor_id),
                )
            made = MailServer(cast, server, registry, sender.id)
            if reports:
                with cast.staff("setup", SETUP) as ctx:
                    calling, rows = _connect_calls(
                        ctx,
                        registry,
                        "zeptomail_reports",
                        given={"server": _HOST},
                        passwords={REPORT_KEY: _SIGNING},
                        wanted=(REPORTS,),
                        reaches=reaches,
                    )
                    made.address = connections.new_callback_key(
                        ctx.db,
                        calling,
                        rows[REPORTS].id,
                        registry=registry,
                        actor_party_id=UUID(ctx.actor_id),
                    )
            yield made
    finally:
        connector_source.install_connector_source(None)
        _CONNECTED.discard(id(cast))
