"""One merchant account per provider (D-2061): the question and its answers.
Written, never run.

Modules: payments.
"""

from __future__ import annotations

import uuid

import pytest
from dotmac_payments import accounts, models
from dotmac_payments.contracts import Conflict
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.test_payments_provider_answers import SCOPE, db  # noqa: F401

FIRST = uuid.uuid4()
SECOND = uuid.uuid4()


def _ask(db: Session, connection, mark="k1", first=False) -> str:  # noqa: F811
    return accounts.account_answer(
        db,
        scope=SCOPE,
        provider="paystack",
        connection_id=connection,
        mark=mark,
        first=first,
    )


def _row(db: Session, connection, mark="k1"):  # noqa: F811
    return db.scalar(
        select(models.ProviderAccount).where(
            models.ProviderAccount.connection_id == connection,
            models.ProviderAccount.account_mark == mark,
        )
    )


def _say(db: Session, row, answer: str, why: str = "seen") -> None:  # noqa: F811
    accounts.answer_account(
        db, scope=SCOPE, account_id=row.id, answer=answer, actor="staff", why=why
    )


def test_the_first_is_the_account_and_every_further_one_is_asked(db) -> None:  # noqa: F811
    assert _ask(db, FIRST, first=True) == "same"
    assert _ask(db, SECOND) == ""
    assert accounts.account_question_open(db, scope=SCOPE, provider="PAYSTACK")
    _say(db, _row(db, SECOND), "same")
    assert _ask(db, SECOND) == "same"
    assert not accounts.account_question_open(db, scope=SCOPE, provider="PAYSTACK")


def test_a_new_key_inside_one_connection_is_asked_again(db) -> None:  # noqa: F811
    assert _ask(db, FIRST, first=True) == "same"
    assert _ask(db, FIRST, "k2", first=True) == ""
    _say(db, _row(db, FIRST, "k2"), "another")
    assert _ask(db, FIRST, "k2", first=True) == "another"
    # what was said of the old key stands
    assert _ask(db, FIRST, "k1") == "same"


def test_two_connections_there_already_are_both_asked(db) -> None:  # noqa: F811
    assert _ask(db, FIRST) == ""
    assert _ask(db, SECOND) == ""


def test_a_connection_that_only_tells_seen_first_takes_no_place(db) -> None:  # noqa: F811
    assert _ask(db, SECOND) == ""
    assert _ask(db, FIRST, first=True) == "same"


def test_a_wrong_answer_is_corrected_by_a_new_one(db) -> None:  # noqa: F811
    assert _ask(db, FIRST, first=True) == "same"
    _say(db, _row(db, FIRST), "another", "wrong keys")
    _say(db, _row(db, FIRST), "same", "no, it is ours")
    said = db.scalars(
        select(models.ProviderAccountAnswer.answer).order_by(
            models.ProviderAccountAnswer.answered_at
        )
    ).all()
    assert said == ["same", "another", "same"]


def test_an_answer_says_why_and_not_twice(db) -> None:  # noqa: F811
    assert _ask(db, FIRST, first=True) == "same"
    with pytest.raises(Conflict):
        _say(db, _row(db, FIRST), "same")
    with pytest.raises(Conflict):
        _say(db, _row(db, FIRST), "another", " ")


def test_keys_replaced_before_anybody_answered_block_nothing(db) -> None:  # noqa: F811
    """C8: only the newest mark of a connection is still asked."""
    first, other = uuid.uuid4(), uuid.uuid4()
    for connection, mark, is_first in (
        (first, "a", True),
        (other, "b", False),
        (other, "c", False),
    ):
        accounts.account_answer(
            db,
            scope=SCOPE,
            provider="PAYSTACK",
            connection_id=connection,
            mark=mark,
            first=is_first,
        )
    newest = db.scalar(
        select(models.ProviderAccount).where(models.ProviderAccount.account_mark == "c")
    )
    accounts.answer_account(
        db,
        scope=SCOPE,
        account_id=newest.id,
        answer=accounts.ANOTHER,
        actor="staff",
        why="another",
    )
    assert not accounts.account_question_open(db, scope=SCOPE, provider="PAYSTACK")
