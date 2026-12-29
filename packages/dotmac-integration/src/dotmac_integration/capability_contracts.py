"""The connections integration asks for: what is sent and what comes back.
Plain declarations; the application says whose they are. A published schema is
never edited: a change is a new ``.vN`` id."""

from __future__ import annotations

from typing import Any, Final

from dotmac_kernel.delivery_providers import EMAIL_SEND_COMMAND_SCHEMA

from dotmac_integration import app_feed, media


def _object(required: list[str], **properties: Any) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": required,
        "properties": properties,
    }


_TEXT: dict[str, Any] = {"type": "string", "minLength": 1}
_OPTIONAL: dict[str, Any] = {"type": ["string", "null"]}
#: One change of another app's list, as the connector hands it on: a live record
#: carries ``record``, a removed one ``deleted_at``, never both. ``restore`` is the
#: publisher's mark, where it has one. This and the connector's ``_event`` belong
#: together (tests/unit/test_app_feed_contract.py holds the one against the other).
_FEED_CHANGE: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "source_application",
        "resource",
        "id",
        "version",
        "updated_at",
        "deleted",
    ],
    "properties": {
        "source_application": _TEXT,
        "resource": _TEXT,
        "id": _TEXT,
        "version": {"type": "integer", "minimum": 0},
        "updated_at": _TEXT,
        "deleted": {"type": "boolean"},
        "record": {"type": "object"},
        "deleted_at": _OPTIONAL,
        "restore": _TEXT,
    },
    "if": {"properties": {"deleted": {"const": True}}},
    "then": {"required": ["deleted_at"], "not": {"required": ["record"]}},
    "else": {"required": ["record"], "not": {"required": ["deleted_at"]}},
}
#: action -> what its ``params`` hold
_CHAT_ACTIONS = {
    "send_text": _object(["recipient", "body"], recipient=_TEXT, body=_TEXT),
    "send_template": _object(
        ["recipient", "template_name"],
        recipient=_TEXT,
        template_name=_TEXT,
        language=_OPTIONAL,
        variables={"type": "object"},
        components={"type": "array", "items": {"type": "object"}},
    ),
    "send_media": _object(
        ["recipient", "media_type"],
        recipient=_TEXT,
        media_type=_TEXT,
        caption=_OPTIONAL,
        filename=_OPTIONAL,
        content_type=_OPTIONAL,
        content_base64=_OPTIONAL,
        media_id=_OPTIONAL,
        link=_OPTIONAL,
    ),
    "send_direct_message": _object(
        ["channel", "provider_account_id", "recipient_id", "body"],
        channel=_TEXT,
        provider_account_id=_TEXT,
        recipient_id=_TEXT,
        body=_TEXT,
    ),
    "reply_to_comment": _object(
        ["channel", "provider_account_id", "parent_comment_id", "body"],
        channel=_TEXT,
        provider_account_id=_TEXT,
        parent_comment_id=_TEXT,
        body=_TEXT,
    ),
}
CHAT_COMMAND_SCHEMA: dict[str, Any] = {
    **_object(
        ["action", "params"],
        action={"enum": sorted(_CHAT_ACTIONS)},
        params={"type": "object"},
    ),
    "allOf": [
        {
            "if": {"properties": {"action": {"const": action}}},
            "then": {"properties": {"params": params}},
        }
        for action, params in sorted(_CHAT_ACTIONS.items())
    ],
}


CONTRACTS: Final[
    dict[str, tuple[str, str, dict[str, Any] | None, dict[str, Any] | None]]
] = {
    "records.tell.v1": (
        "integration",
        "Tell an outside address about an event",
        _object(
            ["id", "kind", "record_id", "events", "occurred_at", "fields"],
            id=_TEXT,
            kind=_TEXT,
            record_id=_TEXT,
            events={"type": "array", "items": _TEXT},
            occurred_at=_TEXT,
            fields={"type": "object"},
        ),
        None,
    ),
    "email.send.v1": (
        "messages",
        "Send one rendered email",
        EMAIL_SEND_COMMAND_SCHEMA,
        None,
    ),
    "messaging.send.v1": (
        "messages",
        "Send one chat message",
        CHAT_COMMAND_SCHEMA,
        None,
    ),
    media.MEDIA_FETCH: (
        "communications",
        "The file of a received message",
        media.COMMAND_SCHEMA,
        media.OBSERVATION_SCHEMA,
    ),
    "messaging.templates.list.v1": (
        "communications",
        "The provider's approved message templates",
        _object([]),
        _object(
            ["templates"],
            templates={
                "type": "array",
                "items": _object(
                    ["name", "language", "params"],
                    name=_TEXT,
                    language=_TEXT,
                    params={"type": "integer", "minimum": 0, "maximum": 1},
                ),
            },
        ),
    ),
    "mail.bounce.observation.v1": (
        "communications",
        "A message that could not be delivered",
        _object([]),
        _object(
            ["capability_id", "message_id", "status"],
            capability_id=_TEXT,
            message_id=_TEXT,
            status=_TEXT,
        ),
    ),
    "mail.delivery.observation.v1": (
        "communications",
        "What the mail provider says became of a sent message",
        _object([]),
        _object(
            ["capability_id", "reference", "status"],
            capability_id=_TEXT,
            reference=_TEXT,
            status=_TEXT,
        ),
    ),
    "app.feed.changes.v1": (
        "integration",
        "The changes of another app's list, read page by page",
        None,
        _FEED_CHANGE,
    ),
    "app.feed.summary.v1": (
        "integration",
        "How many records another app holds, and their fingerprint",
        _object(
            ["resource", "window_from", "window_to"],
            resource=_TEXT,
            window_from=_TEXT,
            window_to=_TEXT,
        ),
        _object(
            ["resource", "count", "digest", "from", "to", "settled"],
            resource=_TEXT,
            count={"type": "integer", "minimum": 0},
            digest=_TEXT,
            to=_TEXT,
            settled={"type": "boolean"},
            left_out={"type": "array", "items": _TEXT},
            **{"from": _TEXT},
        ),
    ),
    app_feed.FILE_FETCH: (
        "integration",
        "One file of a record another app holds",
        app_feed.FILE_COMMAND_SCHEMA,
        app_feed.FILE_OBSERVATION_SCHEMA,
    ),
    "app.feed.keys.v1": (
        "integration",
        "Which records another app holds, by their own ids and versions",
        _object(["resource"], resource=_TEXT),
        _object(
            ["resource", "records", "complete"],
            resource=_TEXT,
            records={
                "type": "array",
                "items": _object(
                    ["id", "version", "deleted"],
                    id=_TEXT,
                    version={"type": "integer", "minimum": 0},
                    deleted={"type": "boolean"},
                ),
            },
            complete={"type": "boolean"},
        ),
    ),
    "app.work.find.v1": (
        "integration",
        "Find a job of another application while a person waits",
        _object(["words"], words=_TEXT),
        _object(
            ["more", "items"],
            more={"type": "boolean"},
            items={
                "type": "array",
                "items": _object(
                    ["kind", "id", "number", "title", "project"],
                    kind=_TEXT,
                    id=_TEXT,
                    number={"type": "string"},
                    title={"type": "string"},
                    project={"type": "string"},
                ),
            },
        ),
    ),
    "monitoring.errors.v1": (
        "platform",
        "Send error reports to a monitoring service",
        _object([]),
        _object(["received"], received={"type": "boolean"}),
    ),
}

__all__ = ["CHAT_COMMAND_SCHEMA", "CONTRACTS"]
