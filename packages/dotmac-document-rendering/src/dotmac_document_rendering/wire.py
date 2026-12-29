"""Framing between the renderer and its child: a JSON header and raw bytes.

Nothing here can construct objects from what it reads.
"""

from __future__ import annotations

import json
import struct
from typing import IO, Any, Final

_PREFIX: Final = struct.Struct(">II")
_MAX_HEADER: Final = 65536


class Closed(Exception):
    """The other side ended, or sent something this protocol does not allow."""


def send(stream: IO[bytes], header: dict[str, Any], body: bytes = b"") -> None:
    encoded = json.dumps(header).encode("utf-8")
    stream.write(_PREFIX.pack(len(encoded), len(body)))
    stream.write(encoded)
    stream.write(body)
    stream.flush()


def _exactly(stream: IO[bytes], size: int) -> bytes:
    data = stream.read(size)
    if len(data) != size:
        raise Closed()
    return data


def receive(stream: IO[bytes], *, max_body: int) -> tuple[dict[str, Any], bytes]:
    header_size, body_size = _PREFIX.unpack(_exactly(stream, _PREFIX.size))
    if header_size > _MAX_HEADER or body_size > max_body:
        raise Closed()
    try:
        header = json.loads(_exactly(stream, header_size))
    except (ValueError, RecursionError):
        raise Closed() from None
    if not isinstance(header, dict):
        raise Closed()
    return header, _exactly(stream, body_size)


__all__ = ["Closed", "receive", "send"]
