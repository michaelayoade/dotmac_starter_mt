"""Which statuses of a kind take files added by staff."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel.doctype import KindError, _files_open

_PLAIN = SimpleNamespace(actions=(), start="")
_STEPS = SimpleNamespace(actions=("x",), start="draft")


def test_files_are_off_unless_the_kind_says_so() -> None:
    assert _files_open("thing", False, _STEPS) is None  # type: ignore[arg-type]


def test_true_is_the_start_status_only_and_a_list_names_statuses() -> None:
    assert _files_open("thing", True, _PLAIN) == ()  # type: ignore[arg-type]
    assert _files_open("thing", True, _STEPS) == ("draft",)  # type: ignore[arg-type]
    assert _files_open("thing", ["draft", "open"], _STEPS) == ("draft", "open")  # type: ignore[arg-type]
    with pytest.raises(KindError):
        _files_open("thing", ["open"], _PLAIN)  # type: ignore[arg-type]
