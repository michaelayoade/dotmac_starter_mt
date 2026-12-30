"""What was written off stands in two accounts of the books."""

from __future__ import annotations

from dotmac_assets.money_checks import TOTALS


def test_the_impaired_part_is_added_to_the_impairment_account() -> None:
    (total,) = (t for t in TOTALS if t.code == "assets.written_off")

    assert "written_off - impaired - reserve_used" in total.sql
    assert "coalesce(impairment_account_id, written_off_account_id)" in total.sql
