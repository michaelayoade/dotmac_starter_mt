"""Every difference the audit found has a word, and no word outlives it."""

from __future__ import annotations

from scripts import capability_items
from scripts.capability_items import refusals

_DIFFERS = [{"area": "record", "key": "made.up"}]


def _word(key: str, word: str = "installed", reason: str = "why") -> dict[str, str]:
    return {"area": "record", "key": key, "word": word, "reason": reason}


def test_a_difference_without_a_word_is_refused() -> None:
    assert refusals(_DIFFERS, []) == ["record made.up: no word"]


def test_a_word_that_outlived_its_difference_is_refused() -> None:
    assert refusals([], [_word("made.up")]) == ["record made.up: no longer differs"]


def test_a_word_needs_a_reason_and_is_one_of_three() -> None:
    assert refusals(_DIFFERS, [_word("made.up", "perhaps")])
    assert refusals(_DIFFERS, [_word("made.up", reason=" ")])
    assert refusals(_DIFFERS, [_word("made.up")]) == []


def test_a_missing_drift_file_is_a_failure(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(capability_items, "AUDIT", tmp_path)
    assert capability_items.main() == 1
