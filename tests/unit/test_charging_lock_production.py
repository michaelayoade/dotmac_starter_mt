"""One answer "is this production", kept at start (D-1541).

The word `ENVIRONMENT` never answers by itself: an attached part is production
whatever it says, and a process that kept nothing is production."""

from __future__ import annotations

import pytest
from dotmac_kernel import config
from dotmac_money_flows import provider_money


@pytest.fixture(autouse=True)
def nothing_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "_production", [])


def _start(
    monkeypatch: pytest.MonkeyPatch, word: str, *, attached: bool, stated=None
) -> None:
    """What ``create_app`` does, in the web process and in a worker alike."""
    monkeypatch.setattr(config.settings, "environment", word)
    config.keep_production(config.resolve_production(stated, attached=attached))


def test_a_process_that_kept_nothing_is_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config.settings, "environment", "test")
    assert config.in_production()
    assert not provider_money._test_money_allowed()


@pytest.mark.parametrize("word", ["", "tset", "staging", "production"])
def test_empty_or_unknown_is_production(
    monkeypatch: pytest.MonkeyPatch, word: str
) -> None:
    _start(monkeypatch, word, attached=False)
    assert config.in_production()
    assert not provider_money._test_money_allowed()


def test_a_word_copied_into_the_host_of_an_attached_part_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _start(monkeypatch, "test", attached=True)
    assert config.in_production()
    assert not provider_money._test_money_allowed()


def test_the_word_changed_after_the_start_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _start(monkeypatch, "", attached=False)
    monkeypatch.setattr(config.settings, "environment", "test")
    assert config.in_production()


@pytest.mark.parametrize("attached", [False, True])
def test_a_test_installation_that_states_itself(
    monkeypatch: pytest.MonkeyPatch, attached: bool
) -> None:
    _start(monkeypatch, "", attached=attached, stated="test")
    assert not config.in_production()
    assert provider_money._test_money_allowed()
