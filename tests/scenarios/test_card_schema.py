"""What ex_0016 and ex_0017 put into the database, asked of the database.
Written new, not run.
"""

from __future__ import annotations

from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import create_engine, text


def _rows(database: dict[str, str], sql: str) -> list[tuple]:
    engine = create_engine(database["super"])
    try:
        with engine.connect() as connection:
            return [tuple(row) for row in connection.execute(text(sql))]
    finally:
        engine.dispose()


def test_a_line_may_be_removed_and_its_rate_keeps_ten_places(
    world: World, database: dict[str, str]
) -> None:
    (check,) = _rows(
        database,
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE conname = 'ck_expense_card_lines_status'",
    )[0]
    assert "removed" in check
    assert _rows(
        database,
        "SELECT numeric_precision, numeric_scale FROM information_schema.columns "
        "WHERE table_schema = 'mod_expenses' "
        "AND table_name = 'expense_card_lines' AND column_name = 'rate'",
    ) == [(20, 10)]


def test_refunds_are_kept_apart_by_company_and_never_deleted(
    world: World, database: dict[str, str]
) -> None:
    assert _rows(
        database,
        "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
        "WHERE oid = 'mod_expenses.expense_card_refunds'::regclass",
    ) == [(True, True)]
    assert _rows(
        database,
        "SELECT has_table_privilege('app_user', "
        "'mod_expenses.expense_card_refunds', 'DELETE')",
    ) == [(False,)]


def test_the_keys_between_lines_and_claims_wait_for_the_commit(
    world: World, database: dict[str, str]
) -> None:
    found = dict(
        _rows(
            database,
            "SELECT conname, condeferred FROM pg_constraint "
            "WHERE contype = 'f' AND connamespace = 'mod_expenses'::regnamespace",
        )
    )
    assert found["fk_expense_card_lines_claim_line_id"] is True
    assert found["fk_expense_claim_lines_card_line_id"] is True
    assert found["fk_expense_card_lines_advance_id"] is True
    assert "fk_expense_card_lines_holder" in found
