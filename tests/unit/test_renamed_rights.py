"""What the one road for a renamed right refuses, and where it looks."""

from __future__ import annotations

import pytest
from dotmac_kernel.migrations.renamed_rights import (
    KEPT,
    PLACES,
    carry_settings,
    statement,
)
from dotmac_kernel.migrations.row_security import role_check

OLD, NEW = "a.thing.agree", "b.thing.agree"


@pytest.mark.parametrize(
    "renames",
    [
        {},
        {OLD: OLD},
        {OLD: NEW, "a.thing.end": NEW},  # two rights would become one
        {OLD: NEW, NEW: "c.thing.agree"},
        {OLD: "b.thing'; drop"},
    ],
)
def test_only_one_old_name_to_one_new_one(renames) -> None:
    with pytest.raises(ValueError):
        statement(renames)


def test_every_place_is_carried_and_leftovers_stop_it() -> None:
    said = statement({OLD: NEW})
    for table, column, _ in PLACES:
        assert f"to_regclass('{table}')" in said
        assert column in said
    assert "an old name is left" in said and "a new name is in use" in said
    assert "rolbypassrls" in said
    assert {"audit_events", "domain_setting_history"} <= set(KEPT)


def test_new_alone_in_a_known_place_is_no_refusal() -> None:
    """An earlier step of the same upgrade may have written today's names."""
    said = statement({OLD: NEW})
    assert "old and new both stored: public.role_rights.code" in said
    everywhere = said.split("a new name is in use")[0].split("FOR place IN")[1]
    assert "'public.role_rights.code'" in everywhere


def test_back_is_the_same_road_the_other_way() -> None:
    assert statement({OLD: NEW}, back=True) == statement({NEW: OLD})


def test_every_column_is_seen_and_an_unreadable_one_stops_it() -> None:
    said = statement({OLD: NEW})
    assert (
        "pg_catalog.pg_attribute" in said and "information_schema.columns" not in said
    )
    assert "cannot be read, so cannot be checked" in said


def test_a_step_over_every_organisation_refuses_a_role_that_sees_one() -> None:
    assert "does not see every organisation" in role_check("mf_0011")
    assert role_check("renamed rights") in statement({OLD: NEW})
    with pytest.raises(ValueError):
        role_check("x'; drop")


@pytest.mark.parametrize(
    ("keys", "old", "new"),
    [
        ((), "a", "b"),
        (("grace_days'; drop",), "a", "b"),
        (("grace_days",), "a'", "b"),
        (("grace_days",), "a", "b.c"),
    ],
)
def test_settings_move_only_by_plain_names(keys, old, new) -> None:
    with pytest.raises(ValueError):
        carry_settings(keys, old=old, new=new)
