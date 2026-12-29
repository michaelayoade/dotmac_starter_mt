"""Working an answer out takes no row lock (D-1496).

PostgreSQL refuses a lock in the read-only savepoint a calculation runs in, and
the lock would go with the savepoint anyway. Only the locking clause leaves the
statement: what stands in quotes stays as it is.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from dotmac_kernel import action_preview
from dotmac_kernel.lists import Worked
from sqlalchemy.orm import Session

PLAIN = "SELECT a FROM t WHERE b = ?"


def _sent(statement: str) -> str:
    found, parameters = action_preview._no_row_lock(None, None, statement, (1,))
    assert parameters == (1,)
    return found


@pytest.mark.parametrize(
    "clause",
    [
        "FOR UPDATE",
        "for update",
        "FOR NO KEY UPDATE",
        "FOR SHARE",
        "FOR KEY SHARE",
        "FOR UPDATE NOWAIT",
        "FOR UPDATE SKIP LOCKED",
        "FOR UPDATE OF t",
        'FOR UPDATE OF mod_a.t, "mod_b"."u" SKIP LOCKED',
        "FOR SHARE OF t FOR UPDATE OF u NOWAIT",
    ],
)
def test_each_spelling_of_a_lock_leaves_the_statement(clause: str) -> None:
    assert _sent(f"{PLAIN} {clause}") == PLAIN
    assert _sent(f"{PLAIN}\n{clause}") == PLAIN
    assert _sent(f"({PLAIN} {clause}) AS x") == f"({PLAIN}) AS x"


@pytest.mark.parametrize(
    "statement",
    [
        PLAIN,
        "SELECT a FROM t WHERE b = 'for update'",
        "SELECT a FROM t WHERE b = 'it''s for share'",
        "SELECT a FROM t WHERE b = E'\\' for update'",
        'SELECT a AS "for update" FROM t',
        "SELECT a FROM t -- it's kept for update\n WHERE b = 1",
    ],
)
def test_what_is_no_clause_stays(statement: str) -> None:
    assert _sent(statement) == statement


def test_a_lock_after_a_quoted_text_still_leaves() -> None:
    kept = "SELECT a FROM t WHERE b = 'for update'"
    assert _sent(f"{kept} FOR UPDATE") == kept


def test_a_calculation_that_locks_is_worked_out_and_the_guard_goes() -> None:
    engine = sa.create_engine("sqlite://")
    with Session(engine) as db:
        db.execute(sa.text("CREATE TABLE t (a text)"))
        db.execute(sa.text("INSERT INTO t VALUES ('one')"))
        ctx: Any = SimpleNamespace(db=db, tenant_id=uuid4(), actor_id="me")

        def works(ctx: Any, record_id: str, values: Any) -> Worked:
            # sqlite knows no row lock: the statement runs only without it
            found = ctx.db.execute(sa.text("SELECT a FROM t FOR UPDATE OF t"))
            return Worked(("A",), tuple((row.a,) for row in found))

        assert action_preview.work_out(ctx, works, "1", {}).rows == (("one",),)
        # outside a calculation a statement is sent as it was written
        with pytest.raises(sa.exc.OperationalError):
            db.execute(sa.text("SELECT a FROM t FOR UPDATE"))
