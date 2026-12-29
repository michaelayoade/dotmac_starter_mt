"""Which down device an alarm hangs under, from what the links say. Not run."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from dotmac_network_observability.behind import _root


class _Links:
    def __init__(self, fed: dict[str, list[str]]) -> None:
        self.fed = fed

    def above(self, db: Any, tenant_id: Any, device_ref: str) -> list[str] | None:
        return self.fed.get(device_ref)


def _root_of(
    device: str, fed: dict[str, list[str]], answers: dict[str, str | None]
) -> str | None:
    return _root(None, uuid4(), _Links(fed), device, answers, frozenset())  # type: ignore[arg-type]


def test_it_hangs_under_the_highest_down_device() -> None:
    fed = {"leaf": ["middle"], "middle": ["top"]}
    answers = {"leaf": "down", "middle": "down", "top": "down"}
    assert _root_of("leaf", fed, answers) == "top"


def test_an_unwatched_device_between_is_passed_over() -> None:
    fed = {"leaf": ["switch"], "switch": ["top"]}
    assert _root_of("leaf", fed, {"leaf": "down", "top": "down"}) == "top"


def test_a_second_way_that_is_up_keeps_it_its_own() -> None:
    fed = {"leaf": ["one", "two"]}
    assert _root_of("leaf", fed, {"one": "down", "two": "up"}) is None


def test_links_that_do_not_say_keep_it_its_own() -> None:
    assert _root_of("leaf", {}, {"leaf": "down"}) is None


def test_a_ring_keeps_it_its_own() -> None:
    fed = {"a": ["b"], "b": ["a"]}
    assert _root_of("a", fed, {"a": "down", "b": "down"}) is None
