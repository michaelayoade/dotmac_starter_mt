"""The two RouterOS transports behind one small set of operations.

``rows`` reads a menu; ``add``, ``set`` and ``remove`` change one row;
``once`` runs a command that reports and ends. Paths are menu paths such as
``/ip/address``. Both transports return every value as text.
"""

from __future__ import annotations

import base64
import http.client
import json
import socket
import time
from collections.abc import Callable, Mapping
from typing import Final, Protocol
from urllib.parse import quote

from dotmac_connector_routeros.errors import Lost, NotSent, Rejected

Row = dict[str, str]
Opener = Callable[[], socket.socket]
_MAX_REPLY: Final = 32 * 1024 * 1024


class Wire(Protocol):
    def rows(self, path: str, where: Mapping[str, str] | None = None) -> list[Row]: ...

    def add(self, path: str, values: Mapping[str, str]) -> None: ...

    def set(self, path: str, row_id: str, values: Mapping[str, str]) -> None: ...

    def remove(self, path: str, row_id: str) -> None: ...

    def once(self, path: str, values: Mapping[str, str]) -> list[Row]: ...

    def close(self) -> None: ...


def _length(size: int) -> bytes:
    if size < 0x80:
        return bytes([size])
    if size < 0x4000:
        return (size | 0x8000).to_bytes(2, "big")
    if size < 0x200000:
        return (size | 0xC00000).to_bytes(3, "big")
    if size < 0x10000000:
        return (size | 0xE0000000).to_bytes(4, "big")
    return b"\xf0" + size.to_bytes(4, "big")


def sentence(words: list[str]) -> bytes:
    out = bytearray()
    for word in words:
        data = word.encode("utf-8")
        out += _length(len(data)) + data
    return bytes(out) + b"\x00"


class ApiWire:
    """The API protocol (ports 8728 and 8729)."""

    def __init__(
        self, opener: Opener, username: str, password: str, ends: float = float("inf")
    ) -> None:
        self._ends = ends
        self._sock: socket.socket | None = opener()
        self._buffer = b""
        self._received = 0
        try:
            self._talk(["/login", f"=name={username}", f"=password={password}"])
        except Rejected:
            self.close()
            raise NotSent("login_refused") from None
        except (Lost, NotSent):
            self.close()
            raise NotSent("login_unanswered") from None

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None

    def _read(self, size: int) -> bytes:
        assert self._sock is not None
        while len(self._buffer) < size:
            if time.monotonic() > self._ends:
                raise Lost("read_timeout")
            chunk = self._sock.recv(65536)
            if not chunk:
                raise Lost("connection_closed")
            self._received += len(chunk)
            if self._received > _MAX_REPLY:
                raise Lost("reply_too_large")
            self._buffer += chunk
        data, self._buffer = self._buffer[:size], self._buffer[size:]
        return data

    def _word(self) -> str:
        first = self._read(1)[0]
        if first < 0x80:
            size = first
        elif first < 0xC0:
            size = int.from_bytes(bytes([first & 0x3F]) + self._read(1), "big")
        elif first < 0xE0:
            size = int.from_bytes(bytes([first & 0x1F]) + self._read(2), "big")
        elif first < 0xF0:
            size = int.from_bytes(bytes([first & 0x0F]) + self._read(3), "big")
        elif first == 0xF0:
            size = int.from_bytes(self._read(4), "big")
        else:
            raise Lost("reply_malformed")
        if size > _MAX_REPLY:
            raise Lost("reply_too_large")
        return self._read(size).decode("utf-8", errors="replace")

    def _talk(self, words: list[str]) -> list[Row]:
        if self._sock is None:
            raise NotSent("connection_closed")
        if time.monotonic() > self._ends:
            raise NotSent("deadline_passed")
        self._received = 0
        records: list[Row] = []
        refused = False
        try:
            self._sock.sendall(sentence(words))
            while True:
                reply: list[str] = []
                while word := self._word():
                    reply.append(word)
                if not reply:
                    continue
                kind, attributes = reply[0], reply[1:]
                if kind == "!done":
                    break
                if kind == "!fatal":
                    raise Lost("connection_closed")
                if kind == "!trap":
                    refused = True
                elif kind == "!re":
                    pairs = (w[1:].split("=", 1) for w in attributes if w[:1] == "=")
                    records.append({p[0]: p[1] for p in pairs if len(p) == 2})
                elif kind != "!empty":
                    raise Lost("reply_malformed")
        except TimeoutError:
            self.close()
            raise Lost("read_timeout") from None
        except OSError:
            self.close()
            raise Lost("connection_lost") from None
        except Lost:
            self.close()
            raise
        if refused:
            raise Rejected("router_refused")
        return records

    def rows(self, path: str, where: Mapping[str, str] | None = None) -> list[Row]:
        """``where``: equal to every value; the router filters, not we."""
        query = [f"?{k}={v}" for k, v in (where or {}).items()]
        return self._talk([f"{path}/print", *query])

    def add(self, path: str, values: Mapping[str, str]) -> None:
        self._talk([f"{path}/add", *(f"={k}={v}" for k, v in values.items())])

    def set(self, path: str, row_id: str, values: Mapping[str, str]) -> None:
        words = [f"={k}={v}" for k, v in values.items()]
        self._talk([f"{path}/set", f"=.id={row_id}", *words])

    def remove(self, path: str, row_id: str) -> None:
        self._talk([f"{path}/remove", f"=.id={row_id}"])

    def once(self, path: str, values: Mapping[str, str]) -> list[Row]:
        return self._talk([path, *(f"={k}={v}" for k, v in values.items())])


class _Connection(http.client.HTTPConnection):
    """``http.client`` over a socket whose peer has already been proven. Every
    (re)connection goes through the same proof."""

    def __init__(self, opener: Opener) -> None:
        super().__init__("router", 1)
        self._opener = opener

    def connect(self) -> None:
        self.sock = self._opener()


class RestWire:
    """The REST interface (RouterOS 7, www-ssl or www)."""

    def __init__(
        self, opener: Opener, username: str, password: str, ends: float = float("inf")
    ) -> None:
        self._ends = ends
        token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
        self._headers = {
            "Authorization": f"Basic {token}",
            "Content-Type": "application/json",
        }
        self._http = _Connection(opener)
        self._http.connect()  # fail before a change is even composed

    def close(self) -> None:
        self._http.close()

    def _call(self, method: str, path: str, body: object = None) -> object:
        payload = None if body is None else json.dumps(body)
        if time.monotonic() > self._ends:
            raise NotSent("deadline_passed")
        if self._http.sock is None:
            self._http.connect()  # raises NotSent: nothing has been written
        try:
            self._http.request(method, f"/rest{path}", payload, self._headers)
            response = self._http.getresponse()
            data = bytearray()
            while chunk := response.read1(65536):
                data += chunk
                if len(data) > _MAX_REPLY or time.monotonic() > self._ends:
                    break
            if time.monotonic() > self._ends:
                raise TimeoutError
            if response.length:
                raise http.client.IncompleteRead(bytes(data))
        except TimeoutError:
            self.close()
            raise Lost("read_timeout") from None
        except (OSError, http.client.HTTPException):
            self.close()
            raise Lost("connection_lost") from None
        if response.status == 401:
            raise NotSent("login_refused")
        if 400 <= response.status < 500:
            raise Rejected("router_refused")
        if not 200 <= response.status < 300:
            raise Lost("router_error")
        if len(data) > _MAX_REPLY:
            raise Lost("reply_too_large")
        if not data:
            return None
        try:
            return json.loads(data)
        except ValueError:
            raise Lost("reply_malformed") from None

    @staticmethod
    def _as_rows(value: object) -> list[Row]:
        rows: list[Row] = []
        for item in value if isinstance(value, list) else [value]:
            if not isinstance(item, dict):
                raise Lost("reply_malformed")
            rows.append({str(k): str(v) for k, v in item.items()})
        return rows

    def rows(self, path: str, where: Mapping[str, str] | None = None) -> list[Row]:
        if where:  # a bare comma or ampersand would mean something else
            path += "?" + "&".join(
                f"{quote(k, safe='')}={quote(v, safe='')}" for k, v in where.items()
            )
        value = self._call("GET", path)
        return [] if value is None else self._as_rows(value)

    def add(self, path: str, values: Mapping[str, str]) -> None:
        self._call("PUT", path, dict(values))

    def set(self, path: str, row_id: str, values: Mapping[str, str]) -> None:
        self._call("PATCH", f"{path}/{quote(row_id, safe='*')}", dict(values))

    def remove(self, path: str, row_id: str) -> None:
        self._call("DELETE", f"{path}/{quote(row_id, safe='*')}")

    def once(self, path: str, values: Mapping[str, str]) -> list[Row]:
        value = self._call("POST", path, dict(values))
        return [] if value is None else self._as_rows(value)


__all__ = ["ApiWire", "Opener", "RestWire", "Row", "Wire", "sentence"]
