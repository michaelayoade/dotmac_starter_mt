"""The file of a received Messenger or Instagram message: its address is asked
of the Graph API by the message id, then read from the provider's media host
only. No access material is sent with the download: the address is signed."""

from __future__ import annotations

import base64
import re
import time
from collections.abc import Mapping
from typing import Final
from urllib.parse import urlsplit

import httpx
from dotmac_integration.spi import QueryRequest, QueryResult, QueryStatus

MEDIA_FETCH_CAPABILITY_ID: Final = "messaging.media.fetch.v1"
#: The one host this provider serves message files from.
MEDIA_HOST: Final = "lookaside.fbsbx.com"

GRAPH_HOST: Final = "graph.facebook.com"
INSTAGRAM_GRAPH_HOST: Final = "graph.instagram.com"

_ACCOUNT: Final = r"^[A-Za-z0-9_.:-]{1,120}$"
MEDIA_FETCH_CONFIG_SCHEMA: Final[dict[str, object]] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["graph_api_version", "auth_mode", "timeout_seconds"],
    "properties": {
        "graph_api_version": {"type": "string", "pattern": r"^v[0-9]{1,2}\.[0-9]+$"},
        "auth_mode": {"type": "string", "enum": ["oauth", "individual"]},
        "facebook_page_id": {"type": "string", "pattern": _ACCOUNT},
        "instagram_account_id": {"type": "string", "pattern": _ACCOUNT},
        "timeout_seconds": {"type": "number", "minimum": 1, "maximum": 60},
    },
}
#: A message id is one path segment, and never a dot.
_MESSAGE_ID: Final = re.compile(r"[A-Za-z0-9_=$-][A-Za-z0-9_=$.-]{0,199}")


def _allowed(url: str, host: str) -> bool:
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and parts.hostname == host
        and port in (None, 443)
        and parts.username is None
        and parts.password is None
    )


def _refused(code: str) -> QueryResult:
    return QueryResult(QueryStatus.SUCCEEDED, {"refused": code})


def _download(
    client: httpx.Client,
    url: str,
    *,
    headers: Mapping[str, str],
    max_bytes: int,
    seconds: float,
) -> QueryResult:
    """One file from the provider's own host: no redirect, never more than
    ``max_bytes`` held, never longer than ``seconds``."""
    if not _allowed(url, MEDIA_HOST):
        return _refused("not_allowed")
    ends = time.monotonic() + seconds
    held = bytearray()
    with client.stream(
        "GET",
        url,
        headers={**headers, "accept-encoding": "identity"},
        follow_redirects=False,
    ) as response:
        if 300 <= response.status_code < 400:
            return _refused("not_allowed")
        if response.status_code in (401, 403, 404, 410):
            return _refused("gone")
        if response.status_code != 200:
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        if response.headers.get("content-encoding", "identity") != "identity":
            return _refused("not_allowed")
        said = response.headers.get("content-length", "")
        if said.isdigit() and int(said) > max_bytes:
            return _refused("too_large")
        for chunk in response.iter_raw():
            held += chunk
            if len(held) > max_bytes:
                return _refused("too_large")
            if time.monotonic() > ends:
                return QueryResult(QueryStatus.TIMEOUT)
        media_type = response.headers.get("content-type", "")
    return QueryResult(
        QueryStatus.SUCCEEDED,
        {
            "content_base64": base64.b64encode(bytes(held)).decode("ascii"),
            "media_type": media_type.split(";", 1)[0].strip().casefold()[:200],
        },
    )


def _asked_of(
    config: Mapping[str, object], account: str
) -> tuple[str, str] | None:
    """``(Graph host, name of the access secret)`` for the bound account."""
    mode = config.get("auth_mode")
    if mode not in ("oauth", "individual"):
        return None
    if account and account == config.get("facebook_page_id"):
        host, secret = GRAPH_HOST, "facebook_page_access_token"
    elif account and account == config.get("instagram_account_id"):
        host, secret = INSTAGRAM_GRAPH_HOST, "instagram_login_access_token"
    else:
        return None
    if mode == "oauth":
        return GRAPH_HOST, "meta_oauth_access_token"
    return host, secret


def _address_of(body: object, position: int) -> str | None:
    """The file address Graph gives for attachment ``position`` of a message."""
    if not isinstance(body, Mapping):
        return None
    held = body.get("attachments")
    data = held.get("data") if isinstance(held, Mapping) else None
    if not isinstance(data, list) or not 0 <= position < len(data):
        return None
    item = data[position]
    if not isinstance(item, Mapping):
        return None
    for name in ("image_data", "video_data"):
        part = item.get(name)
        if isinstance(part, Mapping) and isinstance(part.get("url"), str):
            return str(part["url"])
    url = item.get("file_url")
    return url if isinstance(url, str) else None


class MetaSocialMediaFetchHandler:
    """By message id only: the address is the one the Graph API answers with,
    never one that stood in the message or was given by the caller."""

    def __init__(self, transport: httpx.BaseTransport | None) -> None:
        self.transport = transport

    def query(self, request: QueryRequest) -> QueryResult:
        config = request.config
        account = str(request.payload.get("provider_account_scope") or "")
        message_id = str(request.payload.get("provider_message_id") or "")
        found = _asked_of(config, account)
        if found is None or not _MESSAGE_ID.fullmatch(message_id):
            return _refused("not_allowed")
        host, name = found
        token = request.secrets.get(name)
        if not isinstance(token, str) or not token:
            return QueryResult(QueryStatus.UNAUTHORIZED_PROVIDER_SESSION)
        version = str(config.get("graph_api_version"))
        if not re.fullmatch(r"v[0-9]{1,2}\.[0-9]+", version):
            return QueryResult(QueryStatus.INVALID_QUERY)
        seconds = float(str(config.get("timeout_seconds") or 30))
        try:
            position = int(str(request.payload.get("attachment_position") or 0))
            limit = int(str(request.payload.get("max_bytes")))
            with httpx.Client(
                transport=self.transport,
                timeout=seconds,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                answer = client.get(
                    f"https://{host}/{version}/{message_id}",
                    params={"fields": "attachments"},
                    headers={"authorization": f"Bearer {token}"},
                )
                if answer.status_code in (401, 403):
                    return QueryResult(QueryStatus.UNAUTHORIZED_PROVIDER_SESSION)
                if answer.status_code in (400, 404):
                    return _refused("gone")
                if answer.status_code != 200:
                    return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
                url = _address_of(answer.json(), position)
                if url is None:
                    return _refused("gone")
                # No access material goes to the file host.
                return _download(
                    client, url, headers={}, max_bytes=limit, seconds=seconds
                )
        except httpx.TimeoutException:
            return QueryResult(QueryStatus.TIMEOUT)
        except httpx.RequestError:
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        except ValueError:
            return QueryResult(QueryStatus.MALFORMED_PROVIDER_RESPONSE)
