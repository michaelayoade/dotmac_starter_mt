"""The numbers a restore writes down before it replaces the data (D-1795).
Written new, not run."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from dotmac_deployment_foundation.restore_numbers import (
    NUMBERS_FILE,
    came_from_unread,
    database_tag,
    read_counters,
    write_restore_numbers,
)
from dotmac_kernel.app_keys import _database_tag


def _row(last: int, tenant: str | None = "t1", series: str = "invoice"):
    return {"tenant": tenant, "series": series, "period": "2026-03", "last": last}


def _file(key_dir: Path) -> dict:
    return json.loads((key_dir / "web" / NUMBERS_FILE).read_text("utf-8"))


def test_both_counter_tables_are_read_and_a_missing_one_is_skipped() -> None:
    def ask(sql: str) -> str:
        if "to_regclass" in sql:
            return "f" if "platform" in sql else "t"
        return json.dumps([_row(57)])

    assert read_counters(ask) == [_row(57)]
    assert read_counters(lambda sql: "f") is None


def test_the_same_backup_twice_never_takes_the_file_down(tmp_path: Path) -> None:
    assert write_restore_numbers(tmp_path, [_row(57)], read_for="t") is False
    (tmp_path / "web").mkdir()
    assert write_restore_numbers(tmp_path, [_row(57)], read_for="t") is True
    write_restore_numbers(tmp_path, [_row(41), _row(3, None)], read_for="t")
    assert sorted(x["last"] for x in _file(tmp_path)["series"]) == [3, 57]


def test_unread_keeps_the_numbers_and_says_so(tmp_path: Path) -> None:
    (tmp_path / "web").mkdir()
    write_restore_numbers(tmp_path, [_row(57)], read_for="t")
    write_restore_numbers(tmp_path, (), read_for="")
    assert (_file(tmp_path)["read_for"], _file(tmp_path)["series"]) == ("", [_row(57)])


def test_an_unreadable_file_is_written_anew(tmp_path: Path) -> None:
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / NUMBERS_FILE).write_text("{", "utf-8")
    write_restore_numbers(tmp_path, [_row(9)], read_for="t")
    assert _file(tmp_path)["series"] == [_row(9)]
    assert _file(tmp_path)["restores"] == []


@pytest.mark.parametrize(
    ("table", "unread", "came"),
    [("t", "t", True), ("t", "f", False), ("f", "t", False)],
)
def test_a_database_put_back_unread_never_counts_as_read(
    table: str, unread: str, came: bool
) -> None:
    def ask(sql: str) -> str:
        return table if "to_regclass" in sql else unread

    assert came_from_unread(ask) is came


def test_the_tool_and_the_kernel_give_one_number_one_tag() -> None:
    assert database_tag(lambda sql: "7:5:3\n") == _database_tag("7:5:3")
    assert database_tag(lambda sql: "") == ""


def test_hidden_counters_are_asked_as_an_error_and_never_as_none() -> None:
    asked: list[str] = []

    def ask(sql: str) -> str:
        asked.append(sql)
        return "t" if "to_regclass" in sql else "[]"

    read_counters(ask)
    reads = [sql for sql in asked if "jsonb_agg" in sql]
    assert reads and all(sql.startswith("SET row_security = off; ") for sql in reads)


def test_a_damaged_row_never_stops_a_restore(tmp_path: Path) -> None:
    (tmp_path / "web").mkdir()
    document = {"format": "dotmac-restore-numbers/1", "restores": [], "series": [1]}
    (tmp_path / "web" / NUMBERS_FILE).write_text(json.dumps(document), "utf-8")
    write_restore_numbers(tmp_path, [_row(9)], read_for="t")
    assert _file(tmp_path)["series"] == [_row(9)]
