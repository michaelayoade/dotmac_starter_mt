"""D-1855, D-1856: the owner's own ``own`` and ``barred`` conditions may ask a
sub-question; nothing else may, and written SQL inside stays refused. Written,
not run."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from dotmac_kernel.dataset_query import QueryRefused, _check_sql
from dotmac_party.lists import _merged_under
from dotmac_party.models import PartyMerge

_T = sa.Table(
    "read_through",
    sa.MetaData(),
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("under", sa.Uuid),
    sa.Column("source", sa.String),
    sa.Column("ends", sa.Date),
)


def _tree(where: Any) -> Any:
    found = sa.select(_T.c.id).where(where).cte("under_them", recursive=True)
    further = sa.select(_T.c.id).join(found, _T.c.under == found.c.id)
    return _T.c.id.in_(sa.select(found.union_all(further).c.id))


def test_the_owners_condition_walks_a_tree() -> None:
    _check_sql("demo", "a condition", _tree(_T.c.under.is_(None)), through=True)


def test_nothing_else_reads_through() -> None:
    with pytest.raises(QueryRefused, match="no declared"):
        _check_sql("demo", "a condition", _tree(_T.c.under.is_(None)))


@pytest.mark.parametrize(
    "written",
    [sa.text("1 = 1"), sa.literal_column("secret") == 1],
)
def test_written_sql_inside_stays_refused(written: Any) -> None:
    with pytest.raises(QueryRefused):
        _check_sql("demo", "a condition", _tree(written), through=True)


def test_the_two_row_functions_are_known() -> None:
    asked = sa.and_(
        sa.func.replace(_T.c.source, "-", "") == "x",
        _T.c.ends >= sa.func.current_date(),
    )
    _check_sql("demo", "a condition", asked, subqueries=False)


def test_two_merge_chains_stand_in_one_statement() -> None:
    """D-1868: the list's own condition and the filter "merged into" each walk
    the merges."""
    first, second = (
        _merged_under(PartyMerge.kept_party_id == uuid4(), name)
        for name in ("merged_under", "merged_into")
    )
    sa.select(first.c.merged_party_id, second.c.merged_party_id).compile()
