"""The database's migration rows against the heads the running code expects."""

from __future__ import annotations

import pytest
from dotmac_kernel.monitoring.schema import ComposedLines
from dotmac_kernel.prerequisites import installed_bindings

from app.assembly import assembly


@pytest.fixture(scope="module")
def lines() -> ComposedLines:
    return ComposedLines(
        assembly.migration_config,
        assembly.prerequisite_bindings,
        assembly.module_planes,
    )


def _head(lines: ComposedLines, prefix: str) -> str:
    return next(head for head in lines.heads if head.startswith(prefix))


def test_a_database_at_every_head_is_up_to_date(lines) -> None:
    state = lines.compare(lines.heads)

    assert (state.behind, state.ahead, state.checked) == ((), (), True)


def test_an_older_revision_is_behind_and_names_the_module(lines) -> None:
    head = _head(lines, "tk_")
    older = lines._below[head][0]

    state = lines.compare({*lines.heads, older} - {head})

    assert state.behind == (("ticketing", head),)


def test_a_module_with_no_row_at_all_is_behind(lines) -> None:
    state = lines.compare(set(lines.heads) - {_head(lines, "ts_")})

    assert [module for module, _ in state.behind] == ["template_studio"]


def test_an_unknown_newer_revision_is_ahead_not_behind(lines) -> None:
    rows = set(lines.heads) - {_head(lines, "tk_")} | {"tk_9999_newer"}

    state = lines.compare(rows)

    assert (state.behind, state.ahead) == ((), ("ticketing",))


def test_a_row_an_unknown_revision_implies_is_not_missing(lines) -> None:
    """A newer module revision can depend on a newer kernel one: the version
    table then holds no kernel row at all."""
    kernel = next(h for h in lines.heads if h[:4].isdigit())
    rows = set(lines.heads) - {kernel, _head(lines, "tk_")} | {"tk_9999_newer"}

    assert lines.compare(rows).behind == ()


def test_loading_the_lines_leaves_no_bindings_behind(lines) -> None:
    before = installed_bindings()

    ComposedLines(
        assembly.migration_config,
        assembly.prerequisite_bindings,
        assembly.module_planes,
    )

    assert installed_bindings() == before
