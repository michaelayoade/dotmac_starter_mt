"""The file of a received WhatsApp message: its address is asked of the Graph
API by the media id, then read from the provider's media host."""

from __future__ import annotations

import base64
import re
import time
from collections.abc import Mapping
from typing import Final
from urllib.parse import urlsplit

import httpx
from dotmac_integration.spi import QueryRequest, QueryResult, QueryStatus

from dotmac_connector_whatsapp.wire import graph_client

MEDIA_FETCH_CAPABILITY_ID: Final = "messaging.media.fetch.v1"
#: The one host this provider serves message files from.
MEDIA_HOST: Final = "lookaside.fbsbx.com"

MEDIA_FETCH_CONFIG_SCHEMA: Final[dict[str, object]] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["graph_api_version", "timeout_seconds"],
    "properties": {
        "graph_api_version": {"type": "string", "pattern": r"^v[0-9]{1,2}\.[0-9]+$"},
        "timeout_seconds": {"type": "number", "minimum": 1, "maximum": 60},
        "phone_number_id": {"type": "string", "pattern": r"^[0-9]{1,40}$"},
    },
}
_ID: Final = re.compile(r"[0-9]{1,64}")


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


class WhatsAppMediaFetchHandler:
    """By media id only: an address given by the caller is never read."""

    def __init__(self, transport: httpx.BaseTransport | None) -> None:
        self.transport = transport

    def query(self, request: QueryRequest) -> QueryResult:
        config = request.config
        token = request.secrets.get("access_token")
        if not isinstance(token, str) or not token:
            return QueryResult(QueryStatus.UNAUTHORIZED_PROVIDER_SESSION)
        media_id = str(request.payload.get("provider_media_id") or "")
        account = str(request.payload.get("provider_account_scope") or "")
        ours = str(config.get("phone_number_id") or account)
        if not _ID.fullmatch(media_id) or not _ID.fullmatch(account) or account != ours:
            return _refused("not_allowed")
        version = str(config.get("graph_api_version"))
        if not re.fullmatch(r"v[0-9]{1,2}\.[0-9]+", version):
            return QueryResult(QueryStatus.INVALID_QUERY)
        seconds = float(str(config.get("timeout_seconds") or 30))
        limit = int(str(request.payload.get("max_bytes")))
        bearer = {"authorization": f"Bearer {token}"}
        try:
            with graph_client(
                timeout_seconds=seconds, transport=self.transport
            ) as client:
                found = client.get(
                    f"/{version}/{media_id}",
                    params={"phone_number_id": account},
                    headers=bearer,
                )
                if found.status_code in (401, 403):
                    return QueryResult(QueryStatus.UNAUTHORIZED_PROVIDER_SESSION)
                if found.status_code in (400, 404):
                    return _refused("gone")
                if found.status_code != 200:
                    return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
                body = found.json()
                if not isinstance(body, Mapping):
                    return QueryResult(QueryStatus.MALFORMED_PROVIDER_RESPONSE)
                size = body.get("file_size")
                if isinstance(size, int) and size > limit:
                    return _refused("too_large")
                return _download(
                    client,
                    str(body.get("url") or ""),
                    headers=bearer,
                    max_bytes=limit,
                    seconds=seconds,
                )
        except httpx.TimeoutException:
            return QueryResult(QueryStatus.TIMEOUT)
        except httpx.RequestError:
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        except ValueError:
            return QueryResult(QueryStatus.MALFORMED_PROVIDER_RESPONSE)
