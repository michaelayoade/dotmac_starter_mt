"""What the nightly run leaves alone: runs still needed, and the databases a
restore keeps. No Docker."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from dotmac_deployment_foundation import dataset_backup as capture
from dotmac_deployment_foundation.backup_offsite import apply_retention
from dotmac_deployment_foundation.spec import BackupDataset

DAY = 86400
NOW = 100 * DAY


def _dataset() -> BackupDataset:
    return BackupDataset(
        code="primary",
        kind="postgres",
        material="BACKUP_DATABASE_URL",
        retention_days=1,
        keep_last=1,
        checksum="sha256",
        encryption="none",
        restore_proof_max_age_days=30,
        expected_backup_interval_seconds=DAY,
        offsite=None,
        verify=("schema",),
    )


def _run(folder: Path, day: int, holds: tuple[str, ...] = ()) -> Path:
    stem = f"primary_{day:03d}"
    data = f"run {day}".encode()
    (folder / f"{stem}.dump").write_bytes(data)
    manifest = folder / f"{stem}{capture.MANIFEST_SUFFIX}"
    manifest.write_text(
        json.dumps(
            {
                "schema": capture.SCHEMA,
                "holds": list(holds),
                "checksum": "sha256",
                "sequence": day,
                "created_at_epoch": day * DAY,
                "system_identifier": "1",
                "engine": "postgres",
                "artifacts": [
                    {
                        "role": role,
                        "file": f"{stem}.dump",
                        "bytes": len(data),
                        "digest": hashlib.sha256(data).hexdigest(),
                    }
                    for role in ("dump", "catalogue", "globals")
                ],
            }
        )
    )
    return manifest


def _clean(folder: Path) -> list[str]:
    return apply_retention(folder, _dataset(), needs_offsite=False, clock=lambda: NOW)


def test_a_run_a_deploy_still_needs_is_not_removed(tmp_path: Path) -> None:
    open_run, dated, over, plain = (_run(tmp_path, day) for day in (1, 2, 3, 4))
    newest = _run(tmp_path, 5)
    capture.keep_run(open_run, None)
    capture.keep_run(dated, NOW + DAY)
    capture.keep_run(over, NOW - DAY)
    assert _clean(tmp_path) == ["primary_003", "primary_004"]
    assert open_run.exists() and dated.exists() and newest.exists()
    assert not plain.exists()


def test_a_mark_that_cannot_be_read_keeps_the_run(tmp_path: Path) -> None:
    old = _run(tmp_path, 1)
    _run(tmp_path, 5)
    (tmp_path / "primary_001.needed").write_text("??")
    assert _clean(tmp_path) == []
    assert old.exists()


def test_the_newest_good_run_stays_when_a_later_one_is_held(tmp_path: Path) -> None:
    good = _run(tmp_path, 1)
    _run(tmp_path, 2, holds=("database-shrank",))
    assert _clean(tmp_path) == []
    assert good.exists()


def test_only_what_a_restore_leaves_is_recognised() -> None:
    found = capture.kept_databases(
        ["app", "app_failed_1700000000", "app_r0a1b2c", "app_failed_x", "other"],
        frozenset({"app"}),
    )
    assert found == {"app_failed_1700000000": 1700000000, "app_r0a1b2c": 0}
