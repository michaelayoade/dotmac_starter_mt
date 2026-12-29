"""What a CHECK and a length refuse (``scripts/state_checks.py``).

Planted SQL and values, so the cases say what is judged; the real tables are
judged by the start check.
"""

from __future__ import annotations

from scripts import state_checks

_STEPS = """
CREATE TABLE mod_x.orders (
    state VARCHAR(8) DEFAULT 'open' NOT NULL,
    closed_at TIMESTAMP,
    CONSTRAINT ck_orders_state CHECK (state IN ('open', 'done')),
    CONSTRAINT ck_orders_closed
        CHECK ((state = 'done') = (closed_at IS NOT NULL))
);
"""


def _judged(value: str, *more: str) -> list[str]:
    schema = state_checks.Schema()
    schema.read(_STEPS + "".join(more), "planted")
    model = state_checks.Model()
    model.says("mod_x.orders", "state", value, "planted")
    return state_checks.judge(schema, model, []).findings


def test_a_state_the_check_does_not_list_is_a_finding() -> None:
    [finding] = _judged("lapsed")
    assert "ck_orders_state" in finding


def test_a_later_step_that_lets_it_in_ends_the_finding() -> None:
    again = (
        "ALTER TABLE mod_x.orders DROP CONSTRAINT ck_orders_state;"
        "ALTER TABLE mod_x.orders ADD CONSTRAINT ck_orders_state "
        "CHECK (state::text = ANY (ARRAY['open'::text, 'lapsed'::text]));"
    )
    assert _judged("lapsed", again) == []


def test_a_value_longer_than_its_column_is_a_finding() -> None:
    drop = "ALTER TABLE mod_x.orders DROP CONSTRAINT ck_orders_state;"
    [finding] = _judged("set_aside", drop)
    assert "holds 8 characters" in finding


def test_a_check_over_more_columns_refuses_only_what_is_sure() -> None:
    both = "(state <> 'done') OR (closed_at IS NOT NULL)"
    assert not state_checks.refuses(both, "state", "done")
    assert state_checks.refuses("state <> 'done' AND x > 1", "state", "done")
    assert state_checks.refuses("state NOT IN ('open')", "state", "open")
    assert not state_checks.refuses("length(state) < 2", "state", "open")


def test_an_unnamed_check_is_dropped_by_the_name_postgresql_gives_it() -> None:
    schema = state_checks.Schema()
    schema.read(
        "CREATE TABLE mod_x.sent (state TEXT CHECK (state IN ('a')));"
        "ALTER TABLE mod_x.sent DROP CONSTRAINT sent_state_check;",
        "planted",
    )
    assert schema.tables["mod_x.sent"].checks == {}
