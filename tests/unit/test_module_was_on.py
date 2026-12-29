"""Off and never on are told apart; what is not known was on."""

from __future__ import annotations

import pytest
from dotmac_kernel import module_choice


@pytest.fixture
def state(monkeypatch):
    held: dict[str, str] = {"runs": "billing", "ran": "billing,sales"}
    monkeypatch.setattr(module_choice, "_state", held)
    monkeypatch.setattr(module_choice, "_applied", {"sales", "payments"})
    return held


def test_only_one_that_never_ran_is_nobody(state) -> None:
    assert module_choice.never_on() == {"payments"}


def test_a_switch_record_means_it_was_on(state) -> None:
    state["absence"] = '{"payments": {"off_since": ""}}'
    assert not module_choice.never_on()


def test_with_no_history_kept_every_module_was_on(state) -> None:
    state["ran"] = ""
    assert not module_choice.never_on()


def test_the_first_record_of_an_older_installation_names_what_is_off(
    state, monkeypatch
) -> None:
    kept: dict[str, str] = {}
    monkeypatch.setattr(
        module_choice, "_keep", lambda spec, value: kept.update({spec.key: value})
    )
    state.update(ran="", older="yes", number="1")
    module_choice._record_worked()
    assert module_choice.names(kept["modules_ran"]) == {"billing", "sales", "payments"}


def test_switched_off_while_empty_counts_as_never_used(state) -> None:
    state.update(absence='{"sales": {"off_since": "", "empty": true}}', empty="sales")
    assert "sales" in module_choice.never_on()


def test_an_unreadable_record_says_never_of_nothing(state) -> None:
    state["absence"] = "{"
    assert not module_choice.never_on()


def test_a_module_with_no_tables_is_not_called_empty() -> None:
    assert not module_choice.holds_nothing(object())
