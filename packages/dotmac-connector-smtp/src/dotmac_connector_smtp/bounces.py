"""Read the mailbox that bounces come back to.

A mail server accepts a message and may report days later, by another message,
that it could not be delivered (RFC 3464). This reads those reports over IMAP.
The mailbox is opened read only: nothing is marked, moved or deleted. Only a
permanent failure (5.x.x) that names the message it is about is reported.
"""

from __future__ import annotations

import imaplib
import re
import socket
import ssl
from dataclasses import dataclass
from email import message_from_bytes, message_from_string, policy
from email.message import Message
from typing import Final

from dotmac_integration.spi import (
    CapabilityDeclaration,
    ConnectorManifest,
    ConnectorMode,
    Diagnostic,
    EgressDeclaration,
    FleetPortRange,
    FleetTargetDeclaration,
    InboundEvent,
    PollHandler,
    SecretBindingDeclaration,
    SpiRange,
    bound_network_targets,
    require_network_target,
)

CONNECTOR_KEY: Final = "mail_bounces"
CAPABILITY: Final = "mail.bounce.observation.v1"
#: The published contract this connector claims to implement (ADR-0024 10).
CONTRACT: Final = (
    "c3987b5cab0f1b73285ef3795e663ddba214806f7d8600ae4a45d0079e55bd90"
)
PASSWORD: Final = "imap_password"
PORT: Final = 993
_BATCH: Final = 50
#: A report is small; the message it returns may not be, and is not needed.
_READ: Final = 131_072
_TIMEOUT: Final = 30.0
_MESSAGE_ID: Final = re.compile(r"<[A-Za-z0-9._-]{1,128}@[A-Za-z0-9.-]{1,255}>")

MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version="0.1.0a1",
    spi_range=SpiRange.parse(">=1.7,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=CAPABILITY,
            config_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["host", "address", "port", "username"],
                "properties": {
                    "host": {"type": "string", "minLength": 1, "maxLength": 253},
                    "address": {"type": "string", "minLength": 2, "maxLength": 45},
                    "port": {"const": PORT},
                    "username": {"type": "string", "minLength": 1, "maxLength": 320},
                    "folder": {"type": "string", "maxLength": 100},
                },
            },
            modes=frozenset({ConnectorMode.POLL}),
            claims_contract_digest=CONTRACT,
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(name=PASSWORD, description="Mailbox password."),
    ),
    egress=EgressDeclaration(hosts=()),
    fleet_targets=FleetTargetDeclaration(
        port_ranges=(FleetPortRange("tcp", PORT, PORT),)
    ),
)


class MailboxError(RuntimeError):
    """The mailbox could not be read. The text is a fixed code."""


class _Imap(imaplib.IMAP4_SSL):
    """Connects to the checked address; the certificate is verified for the name."""

    def __init__(self, host: str, address: str) -> None:
        self._address = address
        super().__init__(
            host, PORT, ssl_context=ssl.create_default_context(), timeout=_TIMEOUT
        )

    def _create_socket(self, timeout: float | None) -> ssl.SSLSocket:
        sock = socket.create_connection((self._address, PORT), timeout)
        return self.ssl_context.wrap_socket(sock, server_hostname=self.host)


def report_in(raw: bytes) -> tuple[str, str] | None:
    """``(Message-ID of what was sent, status)`` of a permanent failure."""
    message = message_from_bytes(raw, policy=policy.compat32)
    status, sent = "", ""
    for part in message.walk():
        kind = part.get_content_type()
        payload = part.get_payload()
        if kind == "message/delivery-status" and isinstance(payload, list):
            for block in payload:
                if str(block.get("Action", "")).strip().lower() == "failed":
                    status = str(block.get("Status", "")).strip()
        elif kind == "message/rfc822" and isinstance(payload, list) and payload:
            inner = payload[0]
            if isinstance(inner, Message):
                sent = str(inner.get("Message-ID", "")).strip()
        elif kind == "text/rfc822-headers" and isinstance(payload, str):
            sent = str(message_from_string(payload).get("Message-ID", "")).strip()
    if not status.startswith("5.") or not _MESSAGE_ID.fullmatch(sent):
        return None
    return sent, status


@dataclass(frozen=True, slots=True)
class BouncePollHandler:
    def poll(
        self,
        cursor: str | None,
        *,
        config: dict[str, object],
        secrets: dict[str, str],
    ) -> tuple[tuple[InboundEvent, ...], str | None]:
        host, address = str(config["host"]), str(config["address"])
        require_network_target(
            bound_network_targets(config), address=address, port=PORT, protocol="tcp"
        )
        try:
            box = _Imap(host, address)
            try:
                box.login(str(config["username"]), secrets[PASSWORD])
                folder = str(config.get("folder") or "INBOX")
                if box.select(folder, readonly=True)[0] != "OK":
                    raise MailboxError("folder_unreadable")
                validity = (box.response("UIDVALIDITY")[1] or [b""])[0]
                era = (validity or b"").decode("ascii", "replace")
                held_era, _, held = (cursor or "").partition(":")
                last = int(held) if held_era == era and held.isdigit() else 0
                found = box.uid("SEARCH", f"UID {last + 1}:*")[1][0] or b""
                # "n:*" names the newest message even when it is not newer.
                uids = [n for n in (int(x) for x in found.split()) if n > last]
                events = []
                for uid in sorted(uids)[:_BATCH]:
                    data = box.uid("FETCH", str(uid), f"(BODY.PEEK[]<0.{_READ}>)")[1]
                    raw = data[0][1] if data and isinstance(data[0], tuple) else b""
                    report = report_in(raw)
                    if report is not None:
                        events.append(
                            InboundEvent(
                                provider_event_id=f"{era}:{uid}",
                                event_type=CAPABILITY,
                                payload={
                                    "capability_id": CAPABILITY,
                                    "message_id": report[0],
                                    "status": report[1],
                                },
                            )
                        )
                    last = uid
            finally:
                box.logout()
        except (OSError, imaplib.IMAP4.error):
            raise MailboxError("mailbox_unreadable") from None
        return tuple(events), f"{era}:{last}"


@dataclass(frozen=True, slots=True)
class BounceConnector:
    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = ()
    modes: frozenset[ConnectorMode] = frozenset({ConnectorMode.POLL})
    #: The list the worker keeps reading while the connection is on.
    report_list: tuple[str, str] = (CAPABILITY, "bounces")
    report_event_types: tuple[str, ...] = (CAPABILITY,)
    #: Whose messages the reports are about.
    reports_for: str = "smtp"

    def poll_handler_for(self, capability_id: str) -> PollHandler:
        self.manifest.require_declares(capability_id)
        return BouncePollHandler()

    def delivery_report(
        self, event_type: str, payload: dict[str, object]
    ) -> tuple[str, str] | None:
        status = str(payload.get("status") or "")
        sent = str(payload.get("message_id") or "")
        if not sent or not status.startswith("5."):
            return None
        # 5.1.x is about the address itself, which is then blocked.
        return sent, "bounced" if status.startswith("5.1.") else "rejected"

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        if not secrets.get(PASSWORD):
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        return ()


PLUGIN: Final = BounceConnector()
