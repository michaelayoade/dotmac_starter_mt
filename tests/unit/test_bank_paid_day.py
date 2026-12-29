"""The day a bank paid is one that can be: it has come, and the file was made
by then (D-1353). Written new, not run.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from dotmac_banking.bankfile import _day_may_be
from dotmac_kernel.exceptions import BadRequestError


@pytest.mark.parametrize(
    ("days", "words"), [(1, "still to come"), (-1, "made after that day")]
)
def test_a_day_that_cannot_be_is_refused(
    days: int, words: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 6, 10, 12, tzinfo=UTC)
    monkeypatch.setattr(
        "dotmac_banking.bankfile.company_day", lambda db, tenant, at: at.date()
    )
    ctx = SimpleNamespace(db=None, tenant_id=None, now=now)
    file = SimpleNamespace(made_at=now)
    _day_may_be(ctx, file, now.date())  # type: ignore[arg-type]
    with pytest.raises(BadRequestError, match=words):
        _day_may_be(ctx, file, now.date() + timedelta(days=days))  # type: ignore[arg-type]
