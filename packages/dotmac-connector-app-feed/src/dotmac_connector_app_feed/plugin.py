"""Manifest, poll handler and plugin (POLL mode, one page per poll).

The engine stores the cursor this handler returns in the same transaction as the
page's events, and only when the handler returns: every refusal raises.

The cursor is ours to shape, so beside the publisher's opaque position it holds
the last accepted item. That is how a list that goes back or repeats is seen
without reading inside the publisher's cursor.
"""

from __future__ import annotations

import base64
import json
import socket
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any, Final

from dotmac_integration.app_feed import (
    MAX_FEED_ITEMS,
    FeedItem,
    FeedPage,
    FeedRefused,
    decode_feed_page,
    instant,
)
from dotmac_integration.spi import (
    ASK_PERSON,
    SOURCE_RESTORED,
    CapabilityDeclaration,
    ConnectorManifest,
    ConnectorMode,
    Diagnostic,
    EgressDeclaration,
    FleetPortRange,
    FleetTargetDeclaration,
    InboundEvent,
    JobPollResult,
    PollHandler,
    QueryRequest,
    QueryResult,
    QueryStatus,
    RequestHandler,
    SecretBindingDeclaration,
    SpiRange,
)

from dotmac_connector_app_feed.client import (
    CONFIG_SCHEMA,
    KEY_BINDING,
    FeedConfig,
    FeedError,
    FeedFileRefused,
    FeedNeedsPerson,
    FeedSourceUnfinished,
    FeedStop,
    FeedTryAgain,
    checked_resource,
    fetch_file,
    fetch_page,
    fetch_summary,
    parse_config,
)

CONNECTOR_KEY: Final = "app_feed"
VERSION: Final = "0.1.0a2"
CAPABILITY: Final = "app.feed.changes.v1"
SUMMARY_CAPABILITY: Final = "app.feed.summary.v1"
#: The published contract this connector claims to implement (ADR-0024 10).
SUMMARY_CONTRACT: Final = (
    "7127ab72aa66eb6841351c4ad319992d43052610b875e1c5ea974d3e6431b7da"
)
KEYS_CAPABILITY: Final = "app.feed.keys.v1"
KEYS_CONTRACT: Final = (
    "3cdfa8c9283a9f6da994a50e7db44f2fa652b9e5adff8a31f6cedf4c2e2e074f"
)
FILE_CAPABILITY: Final = "app.feed.file.v1"
FILE_CONTRACT: Final = (
    "aad9c722bdbe38d34fa78b8d838be3165ab37d436ff9f971e2ebf79b2331b02f"
)
#: The most that is read to list another list whole; beyond that it says so.
MAX_KEY_PAGES: Final = 50
MAX_KEY_SECONDS: Final = 120.0
RECORD_EVENT: Final = "app.feed.record"
DELETED_EVENT: Final = "app.feed.deleted"
#: What the publisher says of a list it saw every open save of.
_COMPLETE_FENCE: Final = "complete"
_SHAPE_CODES: Final = frozenset({"unknown_shape", "invalid_value"})

_A1_CAPABILITIES: Final = (
    CapabilityDeclaration(
        capability_id=CAPABILITY,
        config_schema=CONFIG_SCHEMA,
        modes=frozenset({ConnectorMode.POLL}),
    ),
    CapabilityDeclaration(
        capability_id=SUMMARY_CAPABILITY,
        config_schema=CONFIG_SCHEMA,
        modes=frozenset({ConnectorMode.REQUEST}),
        claims_contract_digest=SUMMARY_CONTRACT,
    ),
    CapabilityDeclaration(
        capability_id=KEYS_CAPABILITY,
        config_schema=CONFIG_SCHEMA,
        modes=frozenset({ConnectorMode.REQUEST}),
        claims_contract_digest=KEYS_CONTRACT,
    ),
)


def _manifest(
    version: str, capabilities: tuple[CapabilityDeclaration, ...]
) -> ConnectorManifest:
    return ConnectorManifest(
        connector_key=CONNECTOR_KEY,
        version=version,
        spi_range=SpiRange.parse(">=1.8,<2.0"),
        capabilities=capabilities,
        secret_bindings=(
            SecretBindingDeclaration(
                name=KEY_BINDING,
                required=True,
                description="Read key the other application issued for this list.",
            ),
        ),
        egress=EgressDeclaration(hosts=()),
        fleet_targets=FleetTargetDeclaration(
            port_ranges=(
                FleetPortRange("tcp", 80, 80),
                FleetPortRange("tcp", 443, 443),
                FleetPortRange("tcp", 1024, 65535),
            )
        ),
    )


MANIFEST: Final = _manifest(
    VERSION,
    (
        *_A1_CAPABILITIES,
        CapabilityDeclaration(
            capability_id=FILE_CAPABILITY,
            config_schema=CONFIG_SCHEMA,
            modes=frozenset({ConnectorMode.REQUEST}),
            claims_contract_digest=FILE_CONTRACT,
        ),
    ),
)


@dataclass(frozen=True, slots=True)
class _Position:
    after: str | None = None
    updated_at: str | None = None
    item_id: str | None = None
    version: int | None = None
    #: The publisher's restore mark when this position was taken.
    restore: str = ""


def _load(cursor: str | None) -> _Position:
    if cursor is None:
        return _Position()
    try:
        value = json.loads(cursor)
        position = _Position(**value)
        if not isinstance(position.after, str):
            raise ValueError
        instant(position.updated_at)
    except (ValueError, TypeError, FeedRefused):
        raise FeedNeedsPerson("stored_cursor_invalid") from None
    return position


def _advance(position: _Position, page: FeedPage) -> _Position:
    """The position after the whole page, or a refusal of the whole page."""
    if not page.items:
        if page.next_cursor != position.after:
            raise FeedNeedsPerson("cursor_moved_without_items")
        return position
    if page.next_cursor == position.after:
        raise FeedNeedsPerson("cursor_stands_still")
    floor = None if position.updated_at is None else instant(position.updated_at)
    for item in page.items:
        if (item.id, item.version) == (position.item_id, position.version):
            raise FeedNeedsPerson("repeated_item")
        stamp = instant(item.updated_at)
        if floor is not None and stamp < floor:
            raise FeedNeedsPerson("cursor_went_back")
        floor = stamp
    last = page.items[-1]
    return _Position(page.next_cursor, last.updated_at, last.id, last.version)


def _marked(value: str, label: str = "") -> str:
    """A part of an event id for what an answer said of itself, when it said it."""
    if not value:
        return ""
    return f":{label}{sha256(value.encode()).hexdigest()[:12]}"


def _event(
    settings: FeedConfig, resource: str, item: FeedItem, restore: str, fields: str
) -> InboundEvent:
    payload: dict[str, object] = {
        "source_application": settings.source_application,
        "resource": resource,
        "id": item.id,
        "version": item.version,
        "updated_at": item.updated_at,
        "deleted": item.deleted,
    }
    if item.deleted:
        payload["deleted_at"] = item.deleted_at
    else:
        payload["record"] = dict(item.record or {})
    if restore:
        payload["restore"] = restore
    # A restored publisher counts versions again: under its new mark the same
    # number is another change, not one already received. So is a record with
    # other offered fields: its content differs under the same version.
    said = _marked(restore) + _marked(fields, "f")
    return InboundEvent(
        provider_event_id=f"{resource}:{item.id}:{item.version}{said}",
        event_type=DELETED_EVENT if item.deleted else RECORD_EVENT,
        payload=payload,
    )


class AppFeedReads:
    def __init__(
        self,
        resolve: Callable[..., Any],
        connect: Callable[..., socket.socket],
        now: Callable[[], datetime],
    ) -> None:
        self._now = now
        self._resolve = resolve
        self._connect = connect

    def poll(
        self,
        cursor: str | None,
        *,
        config: dict[str, object],
        secrets: dict[str, str],
    ) -> tuple[tuple[InboundEvent, ...], str | None]:
        """Never used by an engine of this SPI: the list is the job's."""
        raise FeedStop("job_key_required")

    def poll_job(
        self,
        job_key: str,
        cursor: str | None,
        *,
        config: dict[str, object],
        secrets: dict[str, str],
    ) -> JobPollResult:
        resource = checked_resource(job_key)
        settings = parse_config(config)
        position = _load(cursor)
        seen: dict[str, str] = {}
        body = fetch_page(
            config,
            secrets,
            resource=resource,
            after=position.after,
            resolve=self._resolve,
            connect=self._connect,
            seen=seen,
        )
        restore = seen.get("restore", "")
        if position.restore and restore != position.restore:
            raise FeedNeedsPerson(SOURCE_RESTORED, (ASK_PERSON, SOURCE_RESTORED))
        try:
            page = decode_feed_page(body)
        except FeedRefused as exc:
            if exc.code == "not_json":  # most often a page cut off on the way
                raise FeedTryAgain("cut_off_page") from None
            if exc.code in _SHAPE_CODES:
                raise FeedStop(exc.code) from None
            raise FeedNeedsPerson(exc.code) from None
        if page.fence != _COMPLETE_FENCE:
            raise FeedNeedsPerson("incomplete_fence")
        # Records are always taken in: long saves that overlap one another keep
        # the horizon behind for good while the list still moves. Only a list
        # with nothing to give and far behind counts as failed.
        behind = self._now() - instant(page.horizon)
        if not page.items and behind > settings.max_lag:
            raise FeedSourceUnfinished(page.horizon)
        if len(page.items) > settings.page_size:
            raise FeedNeedsPerson("too_many_items")
        position = _advance(position, page)
        if page.items:
            position = replace(position, restore=restore)
        fields = seen.get("fields", "")
        events = tuple(
            _event(settings, resource, item, restore, fields) for item in page.items
        )
        # An empty list is still at the beginning.
        stored = (
            None
            if position.after is None
            else json.dumps(
                {k: v for k, v in asdict(position).items() if k != "restore" or v},
                sort_keys=True,
            )
        )
        return JobPollResult(events, stored, page.has_more)


class AppFeedSummary:
    def __init__(
        self,
        resolve: Callable[..., Any],
        connect: Callable[..., socket.socket],
    ) -> None:
        self._resolve = resolve
        self._connect = connect

    def query(self, request: QueryRequest) -> QueryResult:
        asked = request.payload
        resource = str(asked.get("resource") or "")
        try:
            body = fetch_summary(
                request.config,
                request.secrets,
                resource=checked_resource(resource),
                window_from=str(asked.get("window_from")),
                window_to=str(asked.get("window_to")),
                resolve=self._resolve,
                connect=self._connect,
            )
            found = json.loads(body)
            answer = {
                "resource": resource,
                "count": int(found["count"]),
                "digest": str(found["digest"]),
                "from": str(found["from"]),
                "to": str(found["to"]),
                "settled": found["settled"] is True,
            }
            if found.get("left_out"):
                answer["left_out"] = [str(one) for one in found["left_out"]]
        except FeedError:
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        except (ValueError, KeyError, TypeError):
            return QueryResult(QueryStatus.MALFORMED_PROVIDER_RESPONSE)
        return QueryResult(QueryStatus.SUCCEEDED, answer)


class AppFeedFile:
    """One file of one record. The bytes go back to the caller only."""

    def __init__(
        self,
        resolve: Callable[..., Any],
        connect: Callable[..., socket.socket],
    ) -> None:
        self._resolve = resolve
        self._connect = connect

    def query(self, request: QueryRequest) -> QueryResult:
        asked = request.payload
        try:
            content, checksum = fetch_file(
                request.config,
                request.secrets,
                resource=checked_resource(str(asked.get("resource") or "")),
                record_id=str(asked.get("record") or ""),
                file_id=str(asked.get("file") or ""),
                max_bytes=int(asked["max_bytes"]),
                resolve=self._resolve,
                connect=self._connect,
            )
        except FeedFileRefused as exc:
            return QueryResult(QueryStatus.SUCCEEDED, {"refused": exc.code})
        except FeedError:
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        except (ValueError, KeyError, TypeError):
            return QueryResult(QueryStatus.INVALID_QUERY)
        return QueryResult(
            QueryStatus.SUCCEEDED,
            {
                "content_base64": base64.b64encode(content).decode("ascii"),
                "sha256": checksum,
            },
        )


class AppFeedKeys:
    """Every id and version of one list, read from its beginning."""

    def __init__(
        self,
        resolve: Callable[..., Any],
        connect: Callable[..., socket.socket],
    ) -> None:
        self._resolve = resolve
        self._connect = connect

    def query(self, request: QueryRequest) -> QueryResult:
        resource = str(request.payload.get("resource") or "")
        found: dict[str, dict[str, object]] = {}
        after: str | None = None
        more = True
        config = {**request.config, "page_size": MAX_FEED_ITEMS}
        until = time.monotonic() + MAX_KEY_SECONDS
        try:
            checked_resource(resource)
            for _ in range(MAX_KEY_PAGES):
                page = decode_feed_page(
                    fetch_page(
                        config,
                        request.secrets,
                        resource=resource,
                        after=after,
                        resolve=self._resolve,
                        connect=self._connect,
                    )
                )
                for item in page.items:
                    found[item.id] = {
                        "id": item.id,
                        "version": item.version,
                        "deleted": item.deleted,
                    }
                more = page.has_more
                if not more or time.monotonic() > until:
                    break
                after = page.next_cursor
        except FeedError:
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        except (FeedRefused, ValueError):
            return QueryResult(QueryStatus.MALFORMED_PROVIDER_RESPONSE)
        return QueryResult(
            QueryStatus.SUCCEEDED,
            {
                "resource": resource,
                "records": list(found.values()),
                "complete": not more,
            },
        )


class AppFeedPlugin:
    """Process-global plugin; the arguments are seams for tests."""

    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = ()
    modes: frozenset[ConnectorMode] = frozenset(
        {ConnectorMode.POLL, ConnectorMode.REQUEST}
    )

    def __init__(
        self,
        resolve: Callable[..., Any] = socket.getaddrinfo,
        connect: Callable[..., socket.socket] = socket.create_connection,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._reads = AppFeedReads(resolve, connect, now)
        self._summary = AppFeedSummary(resolve, connect)
        self._keys = AppFeedKeys(resolve, connect)
        self._file = AppFeedFile(resolve, connect)

    def request_handler_for(self, capability_id: str) -> RequestHandler:
        self.manifest.require_declares(capability_id)
        if capability_id == FILE_CAPABILITY:
            return self._file
        return self._keys if capability_id == KEYS_CAPABILITY else self._summary

    def poll_handler_for(self, capability_id: str) -> PollHandler:
        self.manifest.require_declares(capability_id)
        return self._reads

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        """Shape and key presence only: no I/O."""
        try:
            parsed = parse_config(config)
        except FeedError as exc:
            return (Diagnostic(ok=False, code=exc.code),)
        if not secrets.get(KEY_BINDING):
            return (Diagnostic(ok=False, code="key_missing"),)
        found = [Diagnostic(ok=True, code="config_valid")]
        if not parsed.tls:  # a developer, this computer only: still said
            found.append(Diagnostic(ok=True, code="plain_tcp_unencrypted"))
        return tuple(found)


PLUGIN: Final = AppFeedPlugin()
