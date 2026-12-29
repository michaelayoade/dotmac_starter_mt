"""A choice on an existing text column: wide enough, or refused."""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from dotmac_kernel.doctype import _same_type
from dotmac_kernel.migrations.choice_checks import check_new_rows

HELD = sa.Enum("new", "waiting_on_customer", native_enum=False, length=19)


def test_a_text_column_wide_enough_takes_a_choice() -> None:
    assert _same_type(sa.String(32), HELD)
    assert _same_type(sa.Text(), HELD)


def test_a_narrow_or_other_column_does_not() -> None:
    assert not _same_type(sa.String(5), HELD)
    assert not _same_type(sa.Integer(), HELD)


def test_only_plain_names_reach_the_statement() -> None:
    with pytest.raises(ValueError):
        check_new_rows(None, schema="s", table="t", column="c", values=["a'b"])
