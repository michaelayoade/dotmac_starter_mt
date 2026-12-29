"""A list nobody reads well is said once a day, and waits for the keepers."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from dotmac_integration import silent_reads
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_kernel.waiting import MINE

NOW = datetime(2030, 1, 10, 12, tzinfo=UTC)


def test_nothing_silent_nothing_said(monkeypatch) -> None:
    monkeypatch.setattr(silent_reads, "silent", lambda *_: [])
    assert silent_reads.tell_silent(None, uuid4(), NOW) == 0


def test_it_is_said_once_for_each_day(monkeypatch) -> None:
    keys: list[str] = []
    monkeypatch.setattr(
        silent_reads, "silent", lambda *_: [(uuid4(), "Books", "suppliers", NOW)]
    )
    monkeypatch.setattr(silent_reads, "company_zone", lambda *_: ZoneInfo("UTC"))
    monkeypatch.setattr(silent_reads, "resolve", lambda *_, **__: 24)
    monkeypatch.setattr(silent_reads, "_told", lambda *_: [uuid4()])
    monkeypatch.setattr(
        silent_reads,
        "raise_notice",
        stand_in(silent_reads.raise_notice, lambda *_, **k: keys.append(k["key"])),
    )
    silent_reads.tell_silent(None, uuid4(), NOW)
    silent_reads.tell_silent(None, uuid4(), NOW.replace(hour=13))
    assert keys[0] == keys[1] == "integration.reads_silent:2030-01-10"


def test_only_keepers_have_it_waiting() -> None:
    ctx = SimpleNamespace()
    assert silent_reads.WAITING.rows(ctx, MINE, lambda _: False, None) == []


def test_only_a_late_list_of_a_connection_not_switched_off() -> None:
    asked: list = []

    class _Db:
        def execute(self, query):
            asked.append(str(query))
            return []

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(silent_reads, "resolve", lambda *_, **__: 24)
        silent_reads.silent(_Db(), uuid4(), NOW)
    assert "success_due_by <" in asked[0] and "NOT IN" in asked[0]


def test_whoever_gives_roles_is_told_too(monkeypatch) -> None:
    asked: list[str] = []
    monkeypatch.setattr(
        silent_reads, "roles_with", lambda db, tenant, code: asked.append(code) or []
    )
    db = SimpleNamespace(scalars=lambda _: SimpleNamespace(all=list))
    silent_reads._told(db, uuid4())
    assert asked == [silent_reads.KEEPS, "access_admin.grants.manage"]
