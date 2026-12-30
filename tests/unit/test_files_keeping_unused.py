"""How long an unused file is kept: nothing goes until somebody sets a time, and
where a kind also declares days the longer wins. Written new, not run."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from dotmac_files import cleanup, own, pictures
from dotmac_kernel.cache import TenantScope

NOW = datetime(2026, 3, 31, 12, 0, tzinfo=UTC)


def _before(monkeypatch, *, days: int, months: int):  # type: ignore[no-untyped-def]
    monkeypatch.setattr(cleanup, "unused_after_days", lambda *a, **k: days)
    monkeypatch.setattr(cleanup, "keep_unused_months", lambda *a, **k: months)
    return cleanup._unused_before(None, TenantScope(uuid4()), "files.record", NOW)


def test_nothing_goes_before_somebody_sets_a_time(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    assert _before(monkeypatch, days=0, months=0) is None


def test_months_end_on_the_months_last_day(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    assert _before(monkeypatch, days=0, months=1) == NOW.replace(month=2, day=28)
    assert _before(monkeypatch, days=0, months=15) == NOW.replace(year=2024, month=12)


def test_the_longer_of_days_and_months_wins(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    assert _before(monkeypatch, days=400, months=1) == NOW - timedelta(days=400)
    assert _before(monkeypatch, days=1, months=1) == NOW.replace(month=2, day=28)


def test_only_files_on_records_have_a_keeping_time() -> None:
    kinds = (own.OWN_FILES, own.STAFF_FILES, own.KEPT_FILES)
    assert all(kind.use.keeping_time for kind in kinds)
    assert not pictures.PHOTO_USE.keeping_time
