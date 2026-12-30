"""An export's records and lines, read as one file."""

from __future__ import annotations

import csv
import io

import pytest
from dotmac_imports.contracts import MalformedSource
from dotmac_imports.documents import (
    DocumentForm,
    LineForm,
    blocks,
    flatten,
    is_document,
)

FORM = DocumentForm((LineForm("Row", "Sheet", "Line"),), needs_document=True)


def _read(data: bytes) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(data.decode("utf-8"))))


def test_each_line_repeats_its_record() -> None:
    file = (
        b"Id,Name\r\nA,First\r\nB,Second\r\n\r\n"
        b"Id,Sheet,Line,Item\r\nx,A,1,Cable\r\ny,A,2,Router\r\n"
    )
    out = _read(flatten(blocks(file, ","), FORM))
    assert out == [
        {"Name": "First", "document": "A", "Row: Item": "Cable"},
        {"Name": "First", "document": "A", "Row: Item": "Router"},
        {"Name": "Second", "document": "B", "Row: Item": ""},
    ]


@pytest.mark.parametrize(
    "file",
    [
        b"Id,Name\r\nA,First\r\n\r\nSheet,Item\r\nZ,Cable\r\n",
        b"Id,Name\r\nA,First\r\nA,Again\r\n\r\nSheet,Item\r\nA,Cable\r\n",
        b"Id,Name\r\n,First\r\n\r\nSheet,Item\r\nA,Cable\r\n",
    ],
)
def test_a_file_that_cannot_be_tied_is_refused(file: bytes) -> None:
    with pytest.raises(MalformedSource):
        flatten(blocks(file, ","), FORM)


def test_an_ordinary_file_is_not_taken_for_one() -> None:
    assert not is_document(blocks(b"Id,Name\r\nA,First\r\n", ","), FORM)
