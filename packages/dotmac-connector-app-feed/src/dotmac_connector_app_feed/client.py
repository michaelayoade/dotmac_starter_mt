"""One request for one page of one list, over the integrator's checked connection.

Which address, on which port, with which certificate name is the connection's;
which list is the polling job's. How the connection is made and bounded is
:mod:`dotmac_integration.checked_connection`. No exception carries an address, a
key or a byte of an answer.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Final
from urllib.parse import urlencode

from dotmac_integration.app_feed import (
    CHECKSUM_HEADER,
    FEED_FORMAT,
    FIELDS_HEADER,
    FORMAT_HEADER,
    KEY_HEADER,
    MAX_FEED_ITEMS,
    RESOURCE_HEADER,
    RESTORE_HEADER,
    SOURCE_HEADER,
    feed_path,
    file_path,
)
from dotmac_integration.checked_connection import (
    CheckedConnectionError,
    checked_get,
)
from dotmac_integration.spi import (
    ASK_PERSON,
    DEFAULT_MAX_LAG_MINUTES,
    DEVELOPER_CONFIG_KEY,
    MAX_LAG_CONFIG_KEY,
    NETWORK_TARGETS_CONFIG_KEY,
    PAGE_SIZE_CONFIG_KEY,
    STOP,
    TRY_AGAIN,
    bound_network_targets,
)

KEY_BINDING: Final = "app_feed_key"
#: Added by the engine at call time; never part of a configuration revision.
_ENGINE_KEYS: Final = frozenset(
    {
        NETWORK_TARGETS_CONFIG_KEY,
        PAGE_SIZE_CONFIG_KEY,
        MAX_LAG_CONFIG_KEY,
        DEVELOPER_CONFIG_KEY,
    }
)
_APPLICATION = re.compile(r"[a-z][a-z0-9_]{1,119}")
_RESOURCE = re.compile(r"[A-Za-z0-9_-]{1,100}")
#: A record's and a file's id become parts of the request path.
_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")

CONFIG_SCHEMA: Final[dict[str, object]] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["address", "port", "source_application"],
    "properties": {
        "address": {"type": "string", "minLength": 2, "maxLength": 253},
        "port": {"type": "integer", "minimum": 1, "maximum": 65535},
        "server_name": {"type": "string", "minLength": 1, "maxLength": 253},
        "ca_certificate": {"type": "string", "minLength": 1},
        "source_application": {"type": "string", "minLength": 2, "maxLength": 120},
        "page_size": {"type": "integer", "minimum": 1, "maximum": MAX_FEED_ITEMS},
        "timeout_seconds": {"type": "number", "minimum": 0.1, "maximum": 120},
        "max_response_bytes": {
            "type": "integer",
            "minimum": 1024,
            "maximum": 67108864,
        },
    },
}


class FeedError(RuntimeError):
    """``code`` is a stable machine code. The subclass is the verdict.

    The engine keeps the exception's type name and ``engine_outcome``.
    """

    engine_outcome: tuple[str, str] = (TRY_AGAIN, "connector_raised")

    def __init__(self, code: str, outcome: tuple[str, str] | None = None) -> None:
        self.code = code
        if outcome is not None:
            self.engine_outcome = outcome
        super().__init__(code)


class FeedTryAgain(FeedError):
    """Waiting can fix it."""


class FeedStop(FeedError):
    """The connection or the other side must be changed first."""

    engine_outcome = (STOP, "refused")


class FeedSourceUnfinished(FeedTryAgain):
    """A save over there is still open and there is nothing left to take in.

    A normal retry and no pause; a type of its own because the engine records
    the type name. ``since`` is how far the list is complete.
    """

    def __init__(self, since: str) -> None:
        self.code = "source_save_unfinished"
        self.since = since
        RuntimeError.__init__(self, f"other app hasn't finished saving since {since}")


class FeedNeedsPerson(FeedError):
    """The list itself looks wrong; somebody has to look. Where they have
    something of their own to do, the raise says the pair (``outcome``)."""

    engine_outcome = (ASK_PERSON, "answer_unusable")


@dataclass(frozen=True, slots=True)
class FeedConfig:
    address: str
    port: int
    source_application: str
    server_name: str | None = None
    ca_certificate: str | None = None
    page_size: int = 100
    timeout_seconds: float = 30.0
    max_response_bytes: int = 8 * 1024 * 1024
    #: How far behind the ``horizon`` of an empty page may be.
    max_lag_minutes: int = DEFAULT_MAX_LAG_MINUTES
    #: What the engine said of itself for this call.
    developer: bool = False

    @property
    def tls(self) -> bool:
        """Always, except a developer reading from this computer."""
        return not (self.developer and _is_this_computer(self.address))

    @property
    def max_lag(self) -> timedelta:
        return timedelta(minutes=self.max_lag_minutes)


def _is_this_computer(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _fits(value: object, rule: Mapping[str, Any]) -> bool:
    """The few rules ``CONFIG_SCHEMA`` uses, checked again at call time."""
    kind = rule["type"]
    if kind == "boolean":
        return isinstance(value, bool)
    if isinstance(value, str) and kind == "string":
        return rule["minLength"] <= len(value) <= rule.get("maxLength", len(value))
    wanted = {"integer": (int,), "number": (int, float)}.get(kind, ())
    return type(value) in wanted and rule["minimum"] <= value <= rule["maximum"]


def parse_config(config: Mapping[str, object]) -> FeedConfig:
    values = {k: v for k, v in config.items() if k not in _ENGINE_KEYS}
    properties = CONFIG_SCHEMA["properties"]
    required = CONFIG_SCHEMA["required"]
    assert isinstance(properties, dict) and isinstance(required, list)
    if set(values) - set(properties) or set(required) - set(values):
        raise FeedStop("config_invalid")
    for name, value in values.items():
        if not _fits(value, properties[name]):
            raise FeedStop("config_invalid")
    # The list's own settings for this run, over the connection's.
    if PAGE_SIZE_CONFIG_KEY in config:
        if not _fits(config[PAGE_SIZE_CONFIG_KEY], properties["page_size"]):
            raise FeedStop("config_invalid")
        values["page_size"] = config[PAGE_SIZE_CONFIG_KEY]
    if MAX_LAG_CONFIG_KEY in config:
        lag = config[MAX_LAG_CONFIG_KEY]
        if not (type(lag) is int and lag >= 1):
            raise FeedStop("config_invalid")
        values["max_lag_minutes"] = lag
    values["developer"] = config.get(DEVELOPER_CONFIG_KEY) is True
    found = FeedConfig(**values)  # type: ignore[arg-type]
    if _APPLICATION.fullmatch(found.source_application) is None:
        raise FeedStop("config_invalid")
    return found


class FeedFileRefused(FeedError):
    """No bytes, for good: ``code`` is ``gone`` or ``too_large``."""

    engine_outcome = (STOP, "refused")


def checked_resource(job_key: str) -> str:
    """The list a polling job names; it becomes part of the request path."""
    if _RESOURCE.fullmatch(job_key) is None:
        raise FeedStop("job_key_invalid")
    return job_key


def _status_refusal(status: int) -> FeedError:
    if status == 429:
        return FeedTryAgain("http_429", (TRY_AGAIN, "throttled"))
    # 409: the other side ended this read for another's sake
    if status in (408, 409, 429) or status >= 500:
        return FeedTryAgain(f"http_{status}")
    if status in (401, 403):
        return FeedStop("login_refused", (STOP, "access_refused"))
    if 300 <= status < 400:
        return FeedStop("redirect_refused")
    if status == 404:
        return FeedStop("no_such_list")
    # Includes 400: the other side no longer accepts our cursor.
    return FeedNeedsPerson("request_refused", (ASK_PERSON, "cursor_invalid"))


def fetch_summary(
    config: Mapping[str, object],
    secrets: Mapping[str, object],
    *,
    resource: str,
    window_from: str,
    window_to: str,
    resolve: Callable[..., Any] = socket.getaddrinfo,
    connect: Callable[..., socket.socket] = socket.create_connection,
) -> bytes:
    """The publisher's count and fingerprint of one period."""
    query = urlencode({"window_from": window_from, "window_to": window_to})
    return _get(
        config,
        secrets,
        resource=resource,
        path=f"/api/v1/{resource}/summary?{query}",
        resolve=resolve,
        connect=connect,
    )


def fetch_page(
    config: Mapping[str, object],
    secrets: Mapping[str, object],
    *,
    resource: str,
    after: str | None,
    resolve: Callable[..., Any] = socket.getaddrinfo,
    connect: Callable[..., socket.socket] = socket.create_connection,
    seen: dict[str, str] | None = None,
) -> bytes:
    """The body of one answer that names the expected application and list.
    ``seen`` receives the publisher's restore mark and the fields it offers."""
    settings = parse_config(config)
    params: dict[str, str] = {"limit": str(settings.page_size)}
    if after is not None:
        params["after"] = after
    return _get(
        config,
        secrets,
        resource=resource,
        path=f"{feed_path(resource)}?{urlencode(params)}",
        resolve=resolve,
        connect=connect,
        seen=seen,
    )


def fetch_file(
    config: Mapping[str, object],
    secrets: Mapping[str, object],
    *,
    resource: str,
    record_id: str,
    file_id: str,
    max_bytes: int,
    resolve: Callable[..., Any] = socket.getaddrinfo,
    connect: Callable[..., socket.socket] = socket.create_connection,
) -> tuple[bytes, str]:
    """``(bytes, the publisher's checksum)`` of one file of a record."""
    if _ID.fullmatch(record_id) is None or _ID.fullmatch(file_id) is None:
        raise FeedStop("id_invalid")
    said: dict[str, str] = {}
    body = _get(
        config,
        secrets,
        resource=resource,
        path=file_path(resource, record_id, file_id),
        resolve=resolve,
        connect=connect,
        seen=said,
        file_limit=max_bytes,
    )
    return body, said.get("checksum", "")


def _get(
    config: Mapping[str, object],
    secrets: Mapping[str, object],
    *,
    resource: str,
    path: str,
    resolve: Callable[..., Any],
    connect: Callable[..., socket.socket],
    seen: dict[str, str] | None = None,
    file_limit: int | None = None,
) -> bytes:
    """The body of one answer that names the expected application and list.
    ``file_limit`` says a file is asked for: its own bound, and "gone" and
    "too large" are final."""
    settings = parse_config(config)
    key = secrets.get(KEY_BINDING)
    if not isinstance(key, str) or not key:
        raise FeedStop("key_missing")
    try:
        response = checked_get(
            bound_network_targets(config),
            settings.address,
            settings.port,
            path=path,
            headers={KEY_HEADER: key, "Accept-Encoding": "identity"},
            tls=settings.tls,
            this_computer=not settings.tls,
            timeout=settings.timeout_seconds,
            max_bytes=(
                settings.max_response_bytes if file_limit is None else file_limit
            ),
            server_name=settings.server_name,
            ca_certificate=settings.ca_certificate,
            resolve=resolve,
            connect=connect,
        )
    except CheckedConnectionError as exc:
        if exc.retryable:
            raise FeedTryAgain(exc.code) from None
        if exc.code == "answer_too_large":
            if file_limit is not None:
                raise FeedFileRefused("too_large") from None
            raise FeedNeedsPerson(exc.code) from None
        raise FeedStop(exc.code) from None
    if file_limit is not None and response.status in (410, 413):
        raise FeedFileRefused("gone" if response.status == 410 else "too_large")
    if response.status != 200:
        raise _status_refusal(response.status)
    _require_origin(response.headers, settings.source_application, resource)
    if seen is not None:
        seen["restore"] = response.headers.get(RESTORE_HEADER.lower(), "")
        seen["fields"] = response.headers.get(FIELDS_HEADER.lower(), "")
        seen["checksum"] = response.headers.get(CHECKSUM_HEADER.lower(), "")
    return response.body


def _require_origin(
    headers: Mapping[str, str], application: str, resource: str
) -> None:
    """The answer must say which format, application and list it is."""
    if headers.get(FORMAT_HEADER.lower()) != FEED_FORMAT:
        raise FeedStop("unknown_format")
    if headers.get(SOURCE_HEADER.lower()) != application:
        raise FeedStop("wrong_application")
    if headers.get(RESOURCE_HEADER.lower()) != resource:
        raise FeedStop("wrong_resource")
    if headers.get("content-encoding", "identity") != "identity":
        raise FeedStop("unknown_format")  # its size could not be bounded
