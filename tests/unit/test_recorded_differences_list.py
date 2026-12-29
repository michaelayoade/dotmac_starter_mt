"""Every line of the list of differences has a class that exists."""

from __future__ import annotations

from pathlib import Path

import pytest
from dotmac_kernel.migrations.difference import CLASSES, unclassed

LIST = Path("app/recorded_differences.tsv")


def test_every_line_on_the_list_has_a_class() -> None:
    lines = LIST.read_text().splitlines()
    assert [x for x in lines if x and not x.startswith("#")]
    assert unclassed(lines) == []


@pytest.mark.parametrize("cls", ["", "fine", "Class wrong"])
def test_an_empty_or_made_up_class_is_found(cls: str) -> None:
    line = f"{cls}\tpublic.x\tcheck\ty\ta\tb"
    assert unclassed(["# said", "", line, f"{CLASSES[0]}\tpublic.x"]) == [line]
