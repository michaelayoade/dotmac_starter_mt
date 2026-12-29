"""What payables books is dated by the company's day, never the UTC date.
Written from the rule; not run."""

from __future__ import annotations

from pathlib import Path

import dotmac_payables

_SOURCES = Path(dotmac_payables.__file__).parent


def test_no_booking_takes_its_day_from_the_utc_instant() -> None:
    for name in ("service", "bills", "returns", "payments"):
        text = (_SOURCES / f"{name}.py").read_text()
        assert "ctx.now.date()" not in text
        assert "astimezone(UTC).date()" not in text
