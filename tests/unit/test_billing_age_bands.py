"""The age band of what is owed."""

from __future__ import annotations

from dotmac_billing.report_datasets import band


def test_bands_end_on_the_days_named() -> None:
    ends = [30, 60, 90]
    assert [band(d, ends) for d in (0, 1, 30, 31, 90, 91)] == [
        "not due", "1-30", "1-30", "31-60", "61-90", "90+",
    ]  # fmt: skip
