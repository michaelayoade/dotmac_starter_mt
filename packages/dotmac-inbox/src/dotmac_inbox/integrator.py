"""The inbox's outside channels, by the integrator: received messages, approved
templates, received files and reviews.

This is the inbox's whole tie to the integrator for them. An app that has both
composes ``with_channels(module)``; the inbox's own module names no integrator.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_integration import CapabilityContract, CapabilityOwner
from dotmac_integration.flows import (
    CALLBACK_POINT,
    FLOW_POINT,
    CallbackSpec,
    FlowSpec,
)
from dotmac_integration.media import MediaRefused, fetch_media
from dotmac_integration.messages import templates_for
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy.orm import Session

from dotmac_inbox.models import Conversation
from dotmac_inbox.screens import reviews
from dotmac_inbox.screens.incoming import apply
from dotmac_inbox.screens.ports import ChannelRefused, install_channel_port

CAPABILITY_ID = "messaging.receive.v1"


_SAID: dict[str, Any] = {"type": "string", "minLength": 1}
_MAYBE: dict[str, Any] = {"type": ["string", "null"]}
#: What every receiving connector emits. A published schema is never edited: a
#: change is a new ``.vN`` id.
RECEIVE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "provider",
        "provider_account_scope",
        "provider_event_id",
        "channel",
    ],
    "properties": {
        "provider": _SAID,
        "provider_account_scope": _SAID,
        "provider_event_id": _SAID,
        "channel": _SAID,
        "observed_at": _SAID,
        "message": {
            "type": "object",
            "required": ["contact_address"],
            "properties": {
                "contact_address": _SAID,
                "body": _MAYBE,
                "contact_name": _MAYBE,
                "subject": _MAYBE,
                "external_message_id": _MAYBE,
                "attachments": {"type": "array", "items": {"type": "object"}},
            },
        },
    },
}


def receive_contract(application: str) -> CapabilityContract:
    """What an app with the inbox declares, among its capability contracts. A
    connector states this schema's digest; a message that doesn't fit is kept
    and shown at its connection."""
    return CapabilityContract(
        capability_id=CAPABILITY_ID,
        owner=CapabilityOwner(application=application, module="inbox"),
        summary="A message received from somebody outside",
        observation_schema=RECEIVE_SCHEMA,
        keep_rejected=True,
    )


INCOMING = CallbackSpec(
    code="inbox_messages",
    # from whichever provider is connected
    connector_key="",
    capability_id=CAPABILITY_ID,
    apply=apply,
)


def reviews_contract(application: str) -> CapabilityContract:
    """What an app that takes reviews in declares among its contracts."""
    return CapabilityContract(
        capability_id=reviews.CAPABILITY_ID,
        owner=CapabilityOwner(application=application, module="inbox"),
        summary="A review somebody left about the company",
        observation_schema=reviews.REVIEW_SCHEMA,
        keep_rejected=True,
    )


#: A list that is asked for is declared per connector.
REVIEWS: Final = FlowSpec(
    code="inbox_reviews",
    label=LocalizedText("inbox.flow.reviews", "Reviews"),
    connector_key="google_business",
    capability_id=reviews.CAPABILITY_ID,
    resource="reviews",
    source_application="",
    apply=reviews.apply,
    record_kinds=(),
)


class _Channels:
    def templates(self, db: Session, tenant_id: UUID, channel: str) -> list[Any]:
        return templates_for(db, tenant_id, channel, "inbox")

    def fetch(
        self,
        sessions: Any,
        tenant_id: UUID,
        installation_id: UUID,
        reference: dict[str, Any],
        max_bytes: int,
    ) -> bytes:
        try:
            return fetch_media(
                sessions,
                tenant_id=tenant_id,
                installation_id=installation_id,
                reference=reference,
                max_bytes=max_bytes,
            )
        except MediaRefused as exc:
            raise ChannelRefused(exc.code) from exc


def _received(application: str) -> list[Any]:
    return [receive_contract(application)]


class _Open:
    """Conversations not resolved: answers go by their connection and no other."""

    def uses(
        self, db: Any, tenant_id: UUID, connection_id: UUID
    ) -> list[tuple[str, int, str]]:
        found = db.scalar(
            sa.select(sa.func.count())
            .select_from(Conversation)
            .where(
                Conversation.tenant_id == tenant_id,
                Conversation.connection_id == connection_id,
                Conversation.status != "resolved",
            )
        )
        return [("conversations not resolved", int(found or 0), "")]


def with_channels(module: ModuleManifest) -> ModuleManifest:
    """The inbox's module, taking messages from the integrator's connections."""
    install_channel_port(_Channels())
    return replace(
        module,
        dependencies=tuple(dict.fromkeys((*module.dependencies, "integration"))),
        contributions=(
            *module.contributions,
            Contribution(CALLBACK_POINT, INCOMING),
            Contribution(FLOW_POINT, REVIEWS),
            Contribution("integration.connection_uses", Partner("inbox", _Open())),
            Contribution(
                "integration.capability_contracts", Partner("inbox", _received)
            ),
        ),
    )


__all__ = ["with_channels"]
