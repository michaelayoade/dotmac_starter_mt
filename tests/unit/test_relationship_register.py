"""The relationship register. Not yet run."""

from __future__ import annotations

from types import SimpleNamespace

import sqlalchemy as sa
from dotmac_assets.models import AssetCategory, AssetDisposal
from dotmac_kernel.doctype import action, steps
from dotmac_kernel.relationships import TYPES, Relationship, _says

from scripts.relationship_contract import (
    BY_HAND,
    WORKED,
    Declared,
    _deletion,
    _end_of_life,
    _ends_by_removal,
)
from scripts.relationship_register import (
    money_cases,
    pages_exit,
    standing,
    unrecorded,
)


def test_the_nine_type_names_are_lasting() -> None:
    assert TYPES == (
        "link",
        "child",
        "details",
        "related",
        "extension",
        "shared",
        "action",
        "event",
        "application",
    )


def test_a_column_with_a_key_says_what_it_is() -> None:
    metadata = sa.MetaData()
    sa.Table("a", metadata, sa.Column("id", sa.Uuid, primary_key=True))
    b = sa.Table(
        "b",
        metadata,
        sa.Column("a_id", sa.Uuid, sa.ForeignKey("a.id")),
        sa.Column("other_id", sa.Uuid),
    )
    assert _says(b.c.a_id)
    assert not _says(b.c.other_id)


def test_an_action_that_needs_a_module_says_which() -> None:
    step = action(
        "pay",
        "Pay",
        right="m.pay",
        from_states=("open",),
        asks=("billing.invoice.settle",),
        needs=True,
    )
    assert steps("status", start="open", actions=(step,)).actions[0].needs


def test_an_applications_flow_says_what_retiring_its_connection_leaves() -> None:
    row = SimpleNamespace(type="application", sort="flows", column="provider_payments")
    said = _end_of_life(row, None, None, None)
    assert said.startswith(BY_HAND)
    assert "keeps what was saved" in said
    assert "nothing waiting on it is applied" in said


def test_a_money_check_is_called_only_where_a_case_asks(tmp_path) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_walk.py").write_text(
        "ASKED = {1, 2, 'made.up'}\n"
        "def _end(db):\n"
        "    assert_money_whole(db, 1, expected=ASKED)\n"
        "def test_named(db):\n"
        "    _end(db)\n"
        "def test_not_named(db):\n"
        "    assert_money_whole(db, 1)\n"
        "def test_broken_off():\n"
        "    broken_off(x, 'act', y)\n"
        "def test_played(world):\n"
        "    play(world, [], answered={3})\n",
        "utf-8",
    )
    assert money_cases(tmp_path) == {
        "tests/test_walk.py::test_named": {1, 2, "made.up"},
        "tests/test_walk.py::test_broken_off": {5, 10},
        "tests/test_walk.py::test_played": {3, 5, 10, 11},
    }


def test_what_a_result_says_nothing_about_is_named() -> None:
    scenarios = [SimpleNamespace(id=f"tests/scenarios/test_x.py::{n}") for n in "abc"]
    data = {
        "relationships": [SimpleNamespace(id="r.one"), SimpleNamespace(id="r.two")],
        "journeys": {"journeys": [SimpleNamespace(scenarios=scenarios)]},
    }
    said = {
        "results": [{"id": "r.one"}],
        "passed": ["r.one", "tests/scenarios/test_x.py::a[1]"],
        "failed": [],
        "skipped": {"tests/scenarios/test_x.py::b": "why"},
    }
    assert unrecorded(data, said) == (
        ["r.two"],
        ["tests/scenarios/test_x.py::b", "tests/scenarios/test_x.py::c"],
    )


def test_a_skipped_or_absent_scenario_is_red_only_for_a_whole_run() -> None:
    assert pages_exit([], ["s"], scenarios_required=True) == 2
    assert pages_exit([], ["s"], scenarios_required=False) == 0
    assert pages_exit([], [], scenarios_required=True) == 0
    assert pages_exit(["r"], [], scenarios_required=False) == 2


def test_an_empty_used_list_calls_no_relationship_unused() -> None:
    row = SimpleNamespace(
        id="r", type="x", sort="", column="", source="a.b", target="c.d", from_key=True
    )
    said = {"results": [], "passed": [], "failed": [], "used": []}
    assert standing([row], (), {}, frozenset(), said)["r"]["used"] == "not run"


def test_a_link_without_a_key_is_not_said_to_have_one() -> None:
    """D-1951: an optional reference is held by the kernel's save alone."""
    said = Declared(())
    keyless = "the kernel's save (no database key)"
    for model, name, by, goes in (
        (AssetCategory, "asset_account_id", keyless, "refused while used"),
        (AssetDisposal, "asset_id", "the database key", "goes with it"),
    ):
        row = Relationship(
            id=f"assets.{name}",
            type="link",
            module="assets",
            source=f"assets.{model.__tablename__}",
            column=name,
            target="",
            target_module="",
        )
        column = model.__table__.c[name]
        deletion = _deletion(row, said, column)
        assert deletion == goes
        assert _ends_by_removal(row, said, deletion, column) == (
            f"{WORKED}{by}: when the other goes, {goes}"
        )
