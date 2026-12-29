"""An asset count against what the books carry."""

from __future__ import annotations

from decimal import Decimal

from dotmac_assets.count_books import against


def test_what_was_not_found_is_said_with_what_it_is_carried_at() -> None:
    said = against(
        [
            ("missing", "NGN", Decimal(1000), Decimal(250)),
            ("found", "NGN", Decimal(500), None),
            ("missing", None, None, None),
        ]
    )

    assert said == [
        ("1 not found, not in the books", "negative"),
        ("1 found, carried at 500.00 NGN", "positive"),
        ("1 not found, carried at 750.00 NGN", "negative"),
    ]
