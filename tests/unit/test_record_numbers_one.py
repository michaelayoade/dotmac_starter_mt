"""A number asked for by command, of a series a module declares."""

from __future__ import annotations

from uuid import uuid4

import pytest
import sqlalchemy as sa
from dotmac_kernel import record_numbers


def _column() -> sa.Column:
    table = sa.Table("things", sa.MetaData(), sa.Column("number", sa.String(20)))
    return table.c.number


def test_one_series_is_declared_one_way() -> None:
    rule = record_numbers.series_rule("Thing", series="test_thing", prefix="TH")
    assert rule in record_numbers.declared_rules()
    with pytest.raises(ValueError, match="twice"):
        record_numbers.series_rule("Thing", series="test_thing", prefix="XX")


def test_without_a_giver_no_number_is_made_up(monkeypatch) -> None:
    monkeypatch.setattr(record_numbers, "_giver", [])
    rule = record_numbers.series_rule("Thing", series="test_thing", prefix="TH")
    with pytest.raises(RuntimeError):
        record_numbers.give_one(None, uuid4(), _column(), rule, uuid4())


def test_a_record_that_has_its_number_is_answered_without_allocating(
    monkeypatch,
) -> None:
    from dotmac_numbering import definitions

    class Held:
        def scalar(self, statement):
            return "TH000007"

    def never(*args, **kwargs):
        raise AssertionError("a second number was asked for")

    monkeypatch.setattr(definitions, "allocate", never)
    monkeypatch.setattr(definitions, "ensure_series", never)
    rule = record_numbers.series_rule("Thing", series="test_thing", prefix="TH")
    given = definitions._give(Held(), uuid4(), _column(), rule, uuid4())
    assert given == "TH000007"
