"""Three faults the walk reader finds in the text, which would each stop a walk
at its first run. Each is planted, and seen as repaired.
"""

from __future__ import annotations

import ast
from types import SimpleNamespace

from dotmac_kernel.lists import KIND_RULES, ActionKind, ActionSpec, LocalizedText

from scripts.walk_presses import code_missing, unmade_fixtures, version_missing

_WORDS = LocalizedText("walks.planted", "Planted")


def _action(**how: object) -> ActionSpec:
    return ActionSpec("give", _WORDS, "walks.give", lambda *a: None, **how)  # type: ignore[arg-type]


def test_a_press_that_asks_the_own_code_and_gives_none() -> None:
    asks = _action(confirm_self=True)
    assert code_missing(asks, {})
    assert code_missing(asks, {"own_code": ""})
    assert not code_missing(asks, {"own_code": "123456"})
    assert not code_missing(_action(), {})


def test_a_record_action_pressed_without_its_version() -> None:
    versioned = SimpleNamespace(version=object())
    change = _action(how=ActionKind.CHANGE)
    assert version_missing(change, versioned, None, KIND_RULES)
    assert version_missing(_action(), versioned, None, KIND_RULES)
    assert not version_missing(change, versioned, "3", KIND_RULES)
    assert not version_missing(_action(on="list"), versioned, None, KIND_RULES)
    look = _action(how=ActionKind.LOOK)
    assert not version_missing(look, versioned, None, KIND_RULES)
    unversioned = SimpleNamespace(version=None)
    assert not version_missing(change, unversioned, None, KIND_RULES)


_CONFTEST = ast.parse("from tests.kit import database, world\n")


def _asked(source: str) -> list[str]:
    return [name for _, name in unmade_fixtures(ast.parse(source), [_CONFTEST])]


def test_a_fixture_the_file_does_not_have() -> None:
    walk = """
import pytest

@pytest.fixture
def cast(world, database):
    yield

def test_salaries(cast, app_key, tmp_path):
    pass
"""
    assert _asked(walk) == ["app_key"]
    assert _asked("from tests.scenarios.name_check import app_key\n" + walk) == []
    assert _asked(walk + "\napp_key = other_walks_key\n") == []


def test_a_parametrized_name_is_no_fixture() -> None:
    walk = """
@pytest.mark.parametrize("kind, amount", [("a", 1)])
def test_each(kind, amount):
    pass
"""
    assert _asked(walk) == []


def test_another_name_counts_only_for_a_fixture() -> None:
    walk = """
online = 3
cast = online

def test_one(cast):
    pass
"""
    assert _asked(walk) == ["cast"]


def test_what_an_imported_fixture_asks_for_is_asked_here() -> None:
    theirs = ast.parse(
        "import pytest\n\n@pytest.fixture\ndef cast(app_key):\n    yield\n"
    )
    walk = "from tests.scenarios.other import cast\n\ndef test_one(cast):\n    pass\n"
    found = unmade_fixtures(ast.parse(walk), [_CONFTEST], lambda name: theirs)
    assert [name for _, name in found] == ["app_key"]


def test_names_that_cannot_be_read_are_said() -> None:
    unread: list[str] = []
    walk = "from tests.scenarios.gone import cast\n\ndef test_one(cast):\n    pass\n"
    unmade_fixtures(ast.parse(walk), [_CONFTEST], lambda name: None, unread)
    assert unread == ["tests.scenarios.gone: its fixtures can't be read"]
