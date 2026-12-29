"""Which modules may be switched off."""

from __future__ import annotations

from types import SimpleNamespace

from dotmac_kernel import module_choice, record_numbers


def _module(code: str, *needs: str, stays_on: str = "") -> SimpleNamespace:
    return SimpleNamespace(code=code, dependencies=needs, stays_on=stays_on)


MODULES = (
    _module("sign_in", stays_on="people sign in with it"),
    _module("base"),
    _module("tickets", "base"),
    _module("screens", "tickets"),
)


def test_only_what_nobody_needs_and_may_go_is_off() -> None:
    off = module_choice.usable_off
    assert off(MODULES, {"sign_in"}) == frozenset()
    assert off(MODULES, {"base"}) == frozenset()
    assert off(MODULES, {"base", "tickets"}) == frozenset()
    every = {"base", "tickets", "screens"}
    assert off(MODULES, every) == frozenset(every)
    assert off(MODULES, {"gone"}) == frozenset()


def test_the_page_can_say_which_module_needs_it() -> None:
    assert module_choice.needed_by(MODULES, {"tickets"})["tickets"] == ["screens"]


def test_who_takes_numbers_keeps_the_giver_on(monkeypatch) -> None:
    modules = (
        _module("numbering"),
        SimpleNamespace(code="customers", dependencies=(), stays_on="", records=()),
    )
    monkeypatch.setattr(record_numbers, "_given_by", ["numbering"])
    monkeypatch.setattr(record_numbers, "_by_command", {"customers": lambda: True})
    assert module_choice.needed_by(modules, ())["numbering"] == ["customers"]
    assert module_choice.usable_off(modules, {"numbering"}) == frozenset()
    both = frozenset({"numbering", "customers"})
    assert module_choice.usable_off(modules, both) == both


def test_the_licence_setting_stops_at_most_switching_on() -> None:
    assert module_choice.STOPS == ("nothing", "switching_on")
    assert module_choice.LICENCE_STOPS.default == "nothing"
