"""Outbound HTTPS only: certificate checked, no redirect, no proxy, bounded."""

from __future__ import annotations

import http.client
import ssl
import time
from collections.abc import Mapping
from email.utils import parsedate_to_datetime
from typing import Protocol
from urllib.parse import urlparse

from .refusal import Refusal

MAX_RESPONSE = 1024 * 1024


class Transport(Protocol):
    #: Seconds the other side's clock was ahead of ours at the last reply.
    skew: float

    def post(
        self, path: str, headers: Mapping[str, str], body: bytes
    ) -> tuple[int, bytes]: ...


class Https:
    def __init__(self, url: str, ca_file: str = "") -> None:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise Refusal("cp_url_invalid")
        self._host, self._port = parsed.hostname, parsed.port or 443
        self._base = parsed.path.rstrip("/")
        self._context = ssl.create_default_context(cafile=ca_file or None)
        self._context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.skew = 0.0

    def post(
        self, path: str, headers: Mapping[str, str], body: bytes
    ) -> tuple[int, bytes]:
        connection = http.client.HTTPSConnection(
            self._host, self._port, timeout=30, context=self._context
        )
        try:
            connection.request(
                "POST", self._base + path, body=body, headers=dict(headers)
            )
            reply = connection.getresponse()
            data = reply.read(MAX_RESPONSE + 1)
            try:
                sent = parsedate_to_datetime(reply.headers["Date"])
                self.skew = sent.timestamp() - time.time()
            except (KeyError, TypeError, ValueError):
                pass
        except (OSError, http.client.HTTPException):
            raise Refusal("cp_unreachable") from None
        finally:
            connection.close()
        if len(data) > MAX_RESPONSE:
            raise Refusal("cp_response")
        return reply.status, data
