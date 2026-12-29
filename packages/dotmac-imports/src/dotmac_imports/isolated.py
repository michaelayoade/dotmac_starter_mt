"""A workbook is read in a process of its own, which is stopped when it takes
too much memory or time.

A small file can unpack into gigabytes, in our reader or inside xlrd before any
limit of ours is looked at, and a time limit inside one process is only looked at
between steps. So the web process never opens a workbook: a child does
(`dotmac_kernel.child_process`), sends back text, and is killed if it grows or
lingers. A spike shorter than the look at its memory is caught by the child
itself, which refuses to answer once its peak passed the limit. On Linux the
kernel also caps its address space.
"""

from __future__ import annotations

import resource
import select
import sys
import threading
import time
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from dotmac_kernel.child_process import Channel, ChildError, ChildProcess

from dotmac_imports import workbook
from dotmac_imports.contracts import MalformedSource

#: Resident memory of the reading process; more and it is stopped.
MAX_MEMORY_BYTES: Final = 512 * 1024 * 1024
#: The kernel's cap on its address space (Linux only), well above the above.
_ADDRESS_SPACE_BYTES: Final = 2 * 1024 * 1024 * 1024
#: Seconds from start to answer, the interpreter's own start included.
MAX_SECONDS: Final = 40.0
_EVERY: Final = 0.1
#: Readers at once in one web or worker process; each may take 512 MB.
MAX_READERS: Final = 2
#: Seconds a request waits for its turn.
MAX_WAIT_SECONDS: Final = 60.0
_READERS = threading.BoundedSemaphore(MAX_READERS)
BUSY_MESSAGE: Final = "too many workbooks are being read; try again in a moment"
_TARGET: Final = "dotmac_imports.isolated:serve"
TOO_LARGE_MESSAGE: Final = "reading the workbook needs too much memory"
TOO_SLOW_MESSAGE: Final = "reading the workbook took too long"
_UNREADABLE: Final = "the file is not a readable workbook"


@dataclass(frozen=True, slots=True)
class Headings:
    sheet: str
    headings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Converted:
    csv: bytes
    #: The workbook as it may be kept: without its macro parts.
    kept: bytes


def read_headings(data: bytes, *, sheet: str, heading_row: int) -> Headings:
    header, _ = run(data, {"op": "headings", "sheet": sheet, "row": heading_row})
    return Headings(str(header["sheet"]), tuple(header["headings"]))  # type: ignore[arg-type]


def sheet_names(data: bytes) -> tuple[str, ...]:
    header, _ = run(data, {"op": "sheets", "sheet": "", "row": 1})
    return tuple(header["sheets"])  # type: ignore[arg-type]


def convert(
    data: bytes,
    *,
    sheet: str,
    heading_row: int,
    text_columns: Collection[str],
    decimal_sign: str,
    max_rows: int,
) -> Converted:
    header, body = run(
        data,
        {
            "op": "convert",
            "sheet": sheet,
            "row": heading_row,
            "text_columns": sorted(text_columns),
            "decimal_sign": decimal_sign,
            "max_rows": max_rows,
        },
    )
    size = int(header["csv"])  # type: ignore[call-overload]
    return Converted(body[:size], body[size:] or data)


def run(
    data: bytes, asked: dict[str, object], *, target: str = _TARGET
) -> tuple[dict[str, object], bytes]:
    """Ask a fresh child, and stop it when it passes a limit."""
    if len(data) > workbook.MAX_FILE_BYTES:
        raise MalformedSource("the file is too large")
    turn = _READERS
    if not turn.acquire(timeout=MAX_WAIT_SECONDS):
        raise MalformedSource(BUSY_MESSAGE)
    try:
        return _ask(data, asked, target)
    finally:
        turn.release()


def _ask(
    data: bytes, asked: dict[str, object], target: str
) -> tuple[dict[str, object], bytes]:
    deadline = time.monotonic() + MAX_SECONDS
    child = ChildProcess.start(target, env={}, memory_limit_bytes=_ADDRESS_SPACE_BYTES)
    try:
        child.send({**asked, "memory": MAX_MEMORY_BYTES}, data, timeout=MAX_SECONDS)
        # poll, not select: a busy server has handles above 1024.
        waiting = select.poll()
        waiting.register(child.fileno(), select.POLLIN)
        while not waiting.poll(_EVERY * 1000):
            if child.memory_used_bytes() > MAX_MEMORY_BYTES:
                raise MalformedSource(TOO_LARGE_MESSAGE)
            if time.monotonic() > deadline:
                raise MalformedSource(TOO_SLOW_MESSAGE)
        header, body = child.receive(
            timeout=max(deadline - time.monotonic(), 1.0),
            max_body=workbook.MAX_CSV_BYTES + 2 * workbook.MAX_UNPACKED_BYTES,
        )
    except ChildError:
        # It died, or the kernel stopped it at the address space limit.
        raise MalformedSource(_UNREADABLE) from None
    finally:
        child.kill()
    if "refused" in header:
        raise MalformedSource(str(header["refused"]))
    return header, body


def serve(channel: Channel) -> None:
    """The child's side: one question, one answer."""
    asked, data = channel.receive(max_body=workbook.MAX_FILE_BYTES, timeout=30)
    try:
        header, body = _answer(asked, data)
        if _peak_memory() > int(asked["memory"]):  # type: ignore[call-overload]
            header, body = {"refused": TOO_LARGE_MESSAGE}, b""
    except MalformedSource as refused:
        header, body = {"refused": str(refused)}, b""
    except MemoryError:
        header, body = {"refused": TOO_LARGE_MESSAGE}, b""
    except Exception:
        # Whatever it raised; its text could quote a cell.
        header, body = {"refused": _UNREADABLE}, b""
    channel.send(header, body, timeout=30)


def _peak_memory() -> int:
    if sys.platform == "linux":
        # Not getrusage: on Linux its peak is carried over from the parent.
        status = Path("/proc/self/status").read_text()
        return 1024 * int(status.partition("VmHWM:")[2].split()[0])
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def _answer(asked: dict[str, object], data: bytes) -> tuple[dict[str, object], bytes]:
    book = workbook.open_workbook(data)
    if asked["op"] == "sheets":
        return {"sheets": [one.name for one in book.sheets]}, b""
    sheet = book.sheet(str(asked["sheet"]) or None)
    row = int(asked["row"])  # type: ignore[call-overload]
    if asked["op"] == "headings":
        headings = book.headings(sheet, row)
        return {"sheet": sheet.name, "headings": list(headings)}, b""
    text = book.to_csv(
        sheet,
        heading_row=row,
        text_columns=set(asked["text_columns"]),  # type: ignore[call-overload]
        decimal_sign=str(asked["decimal_sign"]),
        max_rows=int(asked["max_rows"]),  # type: ignore[call-overload]
    )
    kept = workbook.without_macros(data) if data[:4] == b"PK\x03\x04" else data
    return {"csv": len(text)}, text + (b"" if kept is data else kept)


__all__ = [
    "MAX_MEMORY_BYTES",
    "MAX_READERS",
    "MAX_SECONDS",
    "TOO_LARGE_MESSAGE",
    "TOO_SLOW_MESSAGE",
    "Converted",
    "Headings",
    "convert",
    "read_headings",
    "run",
    "serve",
    "sheet_names",
]
