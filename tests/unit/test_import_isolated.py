"""A workbook is read in a child that is stopped at its limits. The harmful files
are small versions of the review's, so that no machine is put at risk."""

from __future__ import annotations

import io
import struct
import threading
import time
from pathlib import Path

import pytest
import xlwt
from dotmac_imports import isolated, workbook
from dotmac_imports.contracts import MalformedSource
from dotmac_kernel.child_process import Channel

from tests.unit.test_import_workbook import book, sheet, text

ROOT = Path(__file__).resolve().parents[2]


def grows(channel: Channel) -> None:
    channel.receive(max_body=1 << 20, timeout=30)
    held = []
    while len(held) < 400:  # 400 MB at the very most, if nothing stops it
        held.append(bytearray(b"x") * (1 << 20))
        time.sleep(0.002)
    channel.send({"sheet": "S1", "headings": []})


def lingers(channel: Channel) -> None:
    channel.receive(max_body=1 << 20, timeout=30)
    time.sleep(60)


def briefly(channel: Channel) -> None:
    channel.receive(max_body=1 << 20, timeout=30)
    time.sleep(1)
    channel.send({})


def dies(channel: Channel) -> None:
    raise SystemExit(3)


def target(name: str) -> str:
    return f"tests.unit.test_import_isolated:{name}"


def refused(match: str, name: str) -> None:
    with pytest.raises(MalformedSource, match=match):
        isolated.run(b"PK", {}, target=target(name))


def test_a_child_that_grows_is_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(isolated, "MAX_MEMORY_BYTES", 250 * 1024 * 1024)
    refused("too much memory", "grows")


def test_a_child_that_lingers_is_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(isolated, "MAX_SECONDS", 3.0)
    started = time.monotonic()
    refused("took too long", "lingers")
    assert time.monotonic() - started < 20


def test_a_child_that_dies_refuses_the_file() -> None:
    refused("not a readable workbook", "dies")


def long_text_used_often(rows: int) -> bytes:
    head = text("Name")
    return book(sheet(head, *[text("A" * 30_000)] * rows))


def test_a_small_file_that_unpacks_to_too_much_is_refused() -> None:
    data = long_text_used_often(800)  # some kilobytes, 24 MB of CSV
    assert len(data) < 100_000
    with pytest.raises(MalformedSource, match="unpacks to too much"):
        isolated.convert(
            data,
            sheet="",
            heading_row=1,
            text_columns=(),
            decimal_sign="point",
            max_rows=5000,
        )


def test_reading_stops_at_the_row_limit() -> None:
    data = book(sheet(text("a"), *[text("1")] * 5))
    with pytest.raises(MalformedSource, match="more than 3 rows"):
        isolated.convert(
            data,
            sheet="",
            heading_row=1,
            text_columns=(),
            decimal_sign="point",
            max_rows=3,
        )


def test_the_child_answers_as_the_reader_does() -> None:
    data = book(sheet(text("Ref"), text("A")))
    assert isolated.read_headings(data, sheet="", heading_row=1).headings == ("Ref",)
    made = isolated.convert(
        data,
        sheet="",
        heading_row=1,
        text_columns=(),
        decimal_sign="point",
        max_rows=10,
    )
    opened = workbook.Workbook(data)
    assert made.csv == opened.to_csv(opened.sheet())
    assert made.kept == data


def test_an_original_is_never_offered() -> None:
    source = ROOT / "packages/dotmac-imports/src/dotmac_imports"
    web = (source / "web.py").read_text()
    assert "original" not in web
    pages = (source / "pages.py").read_text()
    reads = [line for line in pages.splitlines() if "_bytes(at, run.original" in line]
    assert len(reads) == 1  # to read the workbook again, never to send it


def old_book(*texts: str, names: int = 0) -> bytes:
    """An .xls with a column of texts and, beyond it, ``names`` defined names,
    each the one before it written twice: what xlrd works out while opening."""
    book = xlwt.Workbook()
    page = book.add_sheet("S1")
    page.write(0, 0, "Name")
    for row, value in enumerate(texts, 1):
        page.write(row, 0, value)
    if names:
        records = b""
        for number in range(1, names + 1):
            if number == 1:
                formula = bytes([0x17, 255, 0]) + b"A" * 255
            else:
                before = bytes([0x23]) + struct.pack("<HH", number - 1, 0)
                formula = before + before + bytes([0x08])
            label = f"n{number}".encode()
            body = struct.pack("<HBBHHHBBBB", 0, 0, len(label), len(formula), *[0] * 6)
            body += b"\x00" + label + formula
            records += struct.pack("<HH", 0x0018, len(body)) + body
        links = book._Workbook__all_links_rec  # type: ignore[attr-defined]
        book._Workbook__all_links_rec = lambda: links() + records  # type: ignore[attr-defined]
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def converted(data: bytes) -> bytes:
    return isolated.convert(
        data,
        sheet="",
        heading_row=1,
        text_columns=(),
        decimal_sign="point",
        max_rows=5000,
    ).csv


def test_a_small_old_workbook_that_unpacks_to_too_much_is_refused() -> None:
    data = old_book(*["A" * 30_000] * 800)
    assert len(data) < 100_000
    with pytest.raises(MalformedSource, match="unpacks to too much"):
        converted(data)


def test_names_that_double_inside_xlrd_are_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert converted(old_book("x", names=8)) == b"Name\r\nx\r\n"
    monkeypatch.setattr(isolated, "MAX_MEMORY_BYTES", 200 * 1024 * 1024)
    data = old_book("x", names=20)  # 134 million characters in the last one
    assert len(data) < 20_000
    with pytest.raises(MalformedSource, match="too much memory"):
        converted(data)


def test_two_workbooks_are_read_at_once_and_the_rest_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reading: list[int] = []
    seen: list[int] = []
    lock = threading.Lock()

    class Counted(isolated.ChildProcess):
        @classmethod
        def start(cls, *args: object, **kwargs: object) -> Counted:
            with lock:
                reading.append(1)
                seen.append(len(reading))
            return super().start(*args, **kwargs)  # type: ignore[return-value,arg-type]

        def kill(self) -> int:
            with lock:
                if reading:
                    reading.pop()
            return super().kill()

    monkeypatch.setattr(isolated, "ChildProcess", Counted)
    readers = [
        threading.Thread(
            target=isolated.run,
            args=(b"PK", {}),
            kwargs={"target": target("briefly")},
        )
        for _ in range(4)
    ]
    for reader in readers:
        reader.start()
    for reader in readers:
        reader.join(60)
    assert len(seen) == 4 and max(seen) == 2


def test_who_waits_too_long_for_a_reader_is_told(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(isolated, "MAX_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(isolated, "_READERS", threading.BoundedSemaphore(1))
    with isolated._READERS:
        refused("too many workbooks", "briefly")
