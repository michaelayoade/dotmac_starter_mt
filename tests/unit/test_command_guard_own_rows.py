"""A command may change what it made itself, and nothing another one made."""

from __future__ import annotations

from types import SimpleNamespace

from dotmac_kernel import command_guard


def _row(name: str) -> object:
    return SimpleNamespace(__table__=SimpleNamespace(schema="mod_x", name=name))


def test_a_row_it_made_in_a_declared_table_is_its_own() -> None:
    run = command_guard._Run(frozenset({("mod_x", "papers")}))
    mine = _row("papers")
    command_guard._make_own(run, mine)
    assert command_guard._is_held(run, mine)


def test_other_rows_stay_refused() -> None:
    run = command_guard._Run(frozenset({("mod_x", "papers")}))
    undeclared = _row("others")
    command_guard._make_own(run, undeclared)
    assert not command_guard._is_held(run, undeclared)
    assert not command_guard._is_held(run, _row("papers"))
    other = command_guard._Run(run.tables)
    mine = _row("papers")
    command_guard._make_own(run, mine)
    assert not command_guard._is_held(other, mine)
