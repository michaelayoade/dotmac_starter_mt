"""The change-list page one application reads from another.

There is one format: the page the publishing side's kernel writes
(``dotmac_kernel.resource_api.ChangesPage.as_dict``), live records and deletions
alike. This module reads it and nothing else: no HTTP, storage or authorization.

The body does not say who wrote it, so the publishing route adds three response
headers, named here, and a reader refuses an answer without them. The route is
``GET feed_path(resource)`` with the ``after`` and ``limit`` query parameters and
the read key in ``KEY_HEADER``. The cursor is the publisher's own opaque text.
The path and header names are the kernel's (``resource_api``), which also serves
them (``publish_router``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from dotmac_kernel.resource_api import (
    CHECKSUM_HEADER,
    FEED_FORMAT,
    FIELDS_HEADER,
    FORMAT_HEADER,
    KEY_HEADER,
    MAX_SENT_FILE_BYTES,
    RESOURCE_HEADER,
    RESTORE_HEADER,
    SOURCE_HEADER,
    file_path,
)
from dotmac_kernel.resource_api import feed_path as _kernel_path

#: The kernel's largest page.
MAX_FEED_ITEMS: Final = 1000
MAX_CURSOR_LENGTH: Final = 512
MAX_RECORD_ID_LENGTH: Final = 100

#: One file of one record of a list, asked in request mode.
FILE_FETCH: Final = "app.feed.file.v1"
_ID: Final[dict[str, Any]] = {"type": "string", "minLength": 1, "maxLength": 100}
FILE_COMMAND_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["resource", "record", "file", "max_bytes"],
    "properties": {
        "resource": _ID,
        "record": _ID,
        "file": _ID,
        "max_bytes": {
            "type": "integer",
            "minimum": 1,
            "maximum": MAX_SENT_FILE_BYTES,
        },
    },
}
FILE_OBSERVATION_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "content_base64": {"type": "string"},
        "sha256": {"type": "string", "maxLength": 64},
        "refused": {"type": "string", "enum": ["gone", "too_large"]},
    },
}

_RESOURCE = re.compile(r"[A-Za-z0-9_-]{1,100}")
_PAGE_KEYS: Final = frozenset({"items", "next_cursor", "has_more", "horizon", "fence"})
_RECORD_KEYS: Final = frozenset({"id", "version", "deleted", "updated_at", "record"})
_DELETION_KEYS: Final = frozenset(
    {"id", "version", "deleted", "updated_at", "deleted_at"}
)


class FeedRefused(RuntimeError):
    """A page is refused as a whole. ``code`` never carries a value from it."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def feed_path(resource: str) -> str:
    if not isinstance(resource, str) or _RESOURCE.fullmatch(resource) is None:
        raise FeedRefused("invalid_value")
    return _kernel_path(resource)


@dataclass(frozen=True, slots=True, repr=False)
class FeedItem:
    """One change: a live record, or a deletion (``record`` is then ``None``)."""

    id: str
    version: int
    updated_at: str
    deleted: bool
    record: Mapping[str, Any] | None = None
    deleted_at: str | None = None


@dataclass(frozen=True, slots=True, repr=False)
class FeedPage:
    items: tuple[FeedItem, ...]
    next_cursor: str | None
    has_more: bool
    horizon: str
    fence: str


def instant(value: object) -> datetime:
    """An ISO-8601 time with a timezone, or a refusal."""
    if isinstance(value, str) and len(value) <= 64:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            pass
        else:
            if parsed.tzinfo is not None:
                return parsed
    raise FeedRefused("invalid_value")


def _object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value = dict(pairs)
    if len(value) != len(pairs):
        raise FeedRefused("unknown_shape")  # a key given twice
    return value


def _constant(_name: str) -> object:
    raise FeedRefused("invalid_value")  # NaN and the infinities are not JSON


def _item(raw: object) -> FeedItem:
    if not isinstance(raw, dict) or not isinstance(raw.get("deleted"), bool):
        raise FeedRefused("unknown_shape")
    deleted = raw["deleted"]
    if set(raw) != (_DELETION_KEYS if deleted else _RECORD_KEYS):
        raise FeedRefused("unknown_shape")
    record_id, version = raw["id"], raw["version"]
    if not isinstance(record_id, str) or not 0 < len(record_id) <= MAX_RECORD_ID_LENGTH:
        raise FeedRefused("invalid_value")
    if type(version) is not int or version < 0:
        raise FeedRefused("invalid_value")
    instant(raw["updated_at"])
    if not deleted:
        if not isinstance(raw["record"], dict):
            raise FeedRefused("invalid_value")
        return FeedItem(record_id, version, raw["updated_at"], False, raw["record"])
    if raw["deleted_at"] is not None:
        instant(raw["deleted_at"])
    return FeedItem(
        record_id, version, raw["updated_at"], True, deleted_at=raw["deleted_at"]
    )


def decode_feed_page(raw_body: bytes) -> FeedPage:
    """A whole page or a refusal; nothing is taken from a bad one."""
    try:
        value = json.loads(
            raw_body, object_pairs_hook=_object, parse_constant=_constant
        )
    except FeedRefused:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise FeedRefused("not_json") from None
    if not isinstance(value, dict) or set(value) != _PAGE_KEYS:
        raise FeedRefused("unknown_shape")
    raw_items, cursor = value["items"], value["next_cursor"]
    has_more, fence = value["has_more"], value["fence"]
    if not isinstance(raw_items, list) or not isinstance(has_more, bool):
        raise FeedRefused("invalid_value")
    if len(raw_items) > MAX_FEED_ITEMS:
        raise FeedRefused("too_many_items")
    if cursor is not None and not (
        isinstance(cursor, str) and 0 < len(cursor) <= MAX_CURSOR_LENGTH
    ):
        raise FeedRefused("invalid_value")
    if not isinstance(fence, str) or not 0 < len(fence) <= 64:
        raise FeedRefused("invalid_value")
    instant(value["horizon"])
    items = tuple(_item(raw) for raw in raw_items)
    # The publisher holds one row per record, so a page never names one twice.
    if len({item.id for item in items}) != len(items):
        raise FeedRefused("repeated_item")
    if items and cursor is None:
        raise FeedRefused("cursor_missing")
    if has_more and not items:
        raise FeedRefused("cursor_stands_still")
    return FeedPage(items, cursor, has_more, value["horizon"], fence)


__all__ = [
    "FILE_COMMAND_SCHEMA",
    "FILE_FETCH",
    "FILE_OBSERVATION_SCHEMA",
    "CHECKSUM_HEADER",
    "file_path",
    "FEED_FORMAT",
    "FIELDS_HEADER",
    "FORMAT_HEADER",
    "KEY_HEADER",
    "MAX_CURSOR_LENGTH",
    "MAX_FEED_ITEMS",
    "MAX_RECORD_ID_LENGTH",
    "RESOURCE_HEADER",
    "RESTORE_HEADER",
    "SOURCE_HEADER",
    "FeedItem",
    "FeedPage",
    "FeedRefused",
    "decode_feed_page",
    "feed_path",
    "instant",
]
