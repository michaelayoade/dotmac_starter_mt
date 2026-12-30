"""The nightly backup report, and what a first installation writes."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotmac_deploy_agent.agent import Agent
from dotmac_deployment_control import service
from dotmac_kernel import app_keys


def test_the_agent_sends_names_codes_and_time_only(tmp_path: Path) -> None:
    folder = tmp_path / "backup-status"
    folder.mkdir()
    (folder / "live.json").write_text(
        json.dumps(
            {"checked_at_epoch": 5, "datasets": {"db": ["stale"]}, "other": "no"}
        )
    )
    (folder / "broken.json").write_text("{")
    server = SimpleNamespace(
        state_dir=tmp_path, environments={"live": None, "broken": None, "none": None}
    )
    assert Agent._backups(SimpleNamespace(server=server)) == {
        "live": {"checked_at_epoch": 5, "datasets": {"db": ["stale"]}}
    }


def test_a_malformed_backup_report_is_refused() -> None:
    good = {"live": {"checked_at_epoch": 5, "datasets": {"db": []}}}
    assert service._backup_reports(good) == {
        "live": {"checked_at": 5, "datasets": {"db": []}}
    }
    for bad in (
        {"live": {}},
        {"Live Server": good["live"]},
        {"live": {"checked_at_epoch": 5, "datasets": {"db": ["<script>"]}}},
    ):
        with pytest.raises(service.ReportRefusedError):
            service._backup_reports(bad)


def test_the_first_restore_mark_is_written_once(tmp_path: Path) -> None:
    (tmp_path / "web").mkdir()
    app_keys._first_restore_mark(tmp_path, web_gid=None)
    mark = tmp_path / "web" / "restore.mark"
    first = mark.read_text()
    assert len(first.strip()) >= 8
    app_keys._first_restore_mark(tmp_path, web_gid=None)
    assert mark.read_text() == first
