"""A portal keeps the first opening and refuses an act on a changed page. New
tests, unrun."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from dotmac_kernel.doctype import CUSTOMER, KindError, shown_to
from dotmac_portal import web


def test_only_the_audiences_own_actions_are_sealed() -> None:
    with pytest.raises(KindError):
        shown_to(CUSTOMER, fields=("name",), account="id", sealed=("accept",))


def test_the_first_opening_is_kept_once() -> None:
    now = datetime(2026, 1, 2, tzinfo=UTC)
    asker = SimpleNamespace(
        ctx=SimpleNamespace(now=now, db=SimpleNamespace(flush=lambda: None))
    )
    said = SimpleNamespace(seen="viewed_at", seen_in=("sent",))
    kind = SimpleNamespace(lifecycle=SimpleNamespace(column="status"))
    row = SimpleNamespace(__kind__=kind, status="accepted", viewed_at=None)
    web._first_seen(asker, said, row)  # type: ignore[arg-type]
    assert row.viewed_at is None
    row.status = "sent"
    web._first_seen(asker, said, row)  # type: ignore[arg-type]
    asker.ctx.now = datetime(2026, 1, 3, tzinfo=UTC)
    web._first_seen(asker, said, row)  # type: ignore[arg-type]
    assert row.viewed_at == now


def _pages(monkeypatch: pytest.MonkeyPatch, total: int) -> None:
    def rows(asker, item, *, after=None, record_id=None, under=None):  # type: ignore[no-untyped-def]
        start = int(after or 0)
        end = min(start + 25, total)
        found = [{"facts": [("n", i)]} for i in range(start, end)]
        return found, str(end) if end < total else None

    monkeypatch.setattr(web, "_rows", rows)


def test_every_line_is_read_and_a_record_too_long_is_not_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _pages(monkeypatch, 60)
    rows, complete = web._all_under(None, None, None)  # type: ignore[arg-type]
    assert len(rows) == 60 and complete
    _pages(monkeypatch, web._MOST_LINES + 1)
    assert web._all_under(None, None, None)[1] is False  # type: ignore[arg-type]
