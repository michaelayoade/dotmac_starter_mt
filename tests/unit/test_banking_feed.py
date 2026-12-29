"""Lines received from the bank: the contract and what marks a doubtful one."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from dotmac_banking.commands import FEED_LINE, _double
from dotmac_banking.statement_feed import FeedLineArgs, already_held, feed_contract
from dotmac_connector_mono.plugin import LINE_CONTRACT


def test_the_connector_claims_the_published_contract() -> None:
    assert feed_contract("example").contract_digest == LINE_CONTRACT


def _line(ref: str, words: str, day: int = 5):
    return SimpleNamespace(
        transaction_date=date(2026, 1, day),
        direction=SimpleNamespace(value="credit"),
        external_ref=ref,
        description=words,
    )


def _held(ref: str, words: str, day: int = 5):
    line = _line(ref, words, day)
    line.direction = "credit"
    line.amount = Decimal("10.00")
    return SimpleNamespace(all=lambda model: [line])


def test_a_line_held_under_its_own_feed_reference_is_passed_over() -> None:
    """D-1904: whatever day it works out to now, with or without the bank's
    own reference."""
    held = [(f"{FEED_LINE}a1", None)]
    db = SimpleNamespace(execute=lambda asked: SimpleNamespace(all=lambda: held))

    def taken(txid: str) -> bool:
        args = FeedLineArgs(
            account_id=uuid4(),
            transaction_id=txid,
            day=date(2026, 1, 6),
            direction="credit",
            amount=Decimal("10.00"),
            currency="NGN",
        )
        return already_held(db, uuid4(), args)

    assert taken("a1")
    assert not taken("a2")


def test_a_line_by_file_and_by_feed_is_marked_never_dropped() -> None:
    value, ten = None, Decimal("10.00")
    fed = _line(f"{FEED_LINE}a1", "transfer in", 6)
    assert _double(_held("B77", "TRF FRM X"), value, fed, ten) == "doubtful"
    assert (
        _double(_held(f"{FEED_LINE}a1", "x"), value, _line("B77", "y"), ten)
        == "doubtful"
    )
    # two different ids of the feed are two payments
    assert (
        _double(_held(f"{FEED_LINE}a1", "x"), value, _line(f"{FEED_LINE}a2", "y"), ten)
        == ""
    )
