"""Files outside the database backup (D-1671): the hold, and how it ends."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotmac_deployment_foundation import (
    backup_health,
    backup_offsite,
    cli,
    dataset_backup,
)
from dotmac_deployment_foundation.backup_health import DatasetHealth, write_reports
from dotmac_deployment_foundation.dataset_backup import (
    _NOT_PRODUCTION,
    MANIFEST_SUFFIX,
    SCHEMA,
    _cover,
    _files_hold,
    _holds,
    _left_to_provider,
    _outside,
    files_in_no_backup,
    files_not_named,
    files_sentence,
    verify_run,
)
from dotmac_deployment_foundation.errors import SpecError
from dotmac_deployment_foundation.spec import BackupServer, load_backup

DATABASE = """
[backup]
name = "shop"
[[backup.datasets]]
code = "primary"
kind = "postgres"
retention_days = 7
[backup.datasets.server]
container = "shop-db"
database = "shop"
"""


def _declared(tmp_path: Path, text: str):  # type: ignore[no-untyped-def]
    path = tmp_path / "backup.toml"
    path.write_text(text)
    return load_backup(path).datasets


def _good(accepted: dict[str, int]) -> list:  # type: ignore[type-arg]
    return [(Path("a"), {"holds": [], "files": {"accepted": accepted}})]


def test_the_switch_is_read_and_is_for_a_database_only(tmp_path: Path) -> None:
    (dataset,) = _declared(tmp_path, DATABASE)
    assert dataset.outside_files_kept_by_provider is None
    on = DATABASE.replace(
        "retention_days = 7",
        "retention_days = 7\noutside_files_kept_by_provider = true",
    )
    (dataset,) = _declared(tmp_path, on)
    assert dataset.outside_files_kept_by_provider is True
    with pytest.raises(SpecError):
        _declared(tmp_path, on.replace('"postgres"', '"mongodb"'))


def test_a_person_accepts_the_hold_and_it_stays_accepted() -> None:
    reason = {"files-outside:2": "kept at the provider until the second copy"}
    held, accepted = _files_hold([], {"s3": 2}, reason, left_to_provider=False)
    assert (held, accepted) == (["files-outside:2"], {"s3": 2})
    assert _files_hold(_good(accepted), {"s3": 2}, {}, left_to_provider=False) == (
        [],
        {"s3": 2},
    )


def test_one_file_more_or_another_storage_holds_again() -> None:
    before = _good({"s3": 2})
    for outside in ({"s3": 3}, {"gcs": 1, "s3": 1}):
        held, _ = _files_hold(before, outside, {}, left_to_provider=False)
        assert held == [f"files-outside:{sum(outside.values())}"]


def test_fewer_files_lower_what_was_accepted() -> None:
    held, accepted = _files_hold(
        _good({"s3": 5}), {"s3": 1}, {}, left_to_provider=False
    )
    assert (held, accepted) == ([], {"s3": 1})


def test_an_older_manifest_has_accepted_nothing() -> None:
    old = [(Path("a"), {"holds": []})]
    held, _ = _files_hold(old, {"s3": 1}, {}, left_to_provider=False)
    assert held == ["files-outside:1"]


def test_a_run_held_only_for_files_still_shows_a_shrunk_database() -> None:
    server = BackupServer(container="shop-db", database="shop")
    facts = {"databases": ["shop"], "system_identifier": "1", "database_bytes": 10}
    held = {
        "holds": ["files-outside:1"],
        "created_at_epoch": 1,
        "system_identifier": "1",
        "database_bytes": 1000,
        "rows": {"public.a": 1},
        "artifacts": [{"role": "dump", "bytes": 1000}],
    }
    found = _holds(
        [(Path("a"), held)],
        server,
        facts,
        {"public.a": 1},
        10,
        frozenset({"shop"}),
        [],
        2,
    )
    assert "database-shrank" in found


@pytest.mark.parametrize(
    ("environment", "lifted"),
    [
        ("test", True),
        ("development", True),
        ("production", False),
        ("prod", False),
        ("staging", False),
        ("default", False),
        ("tset", False),
        ("", False),
    ],
)
def test_the_switch_lifts_nothing_in_production(
    tmp_path: Path, environment: str, lifted: bool
) -> None:
    on = DATABASE.replace(
        "retention_days = 7",
        "retention_days = 7\noutside_files_kept_by_provider = true",
    )
    (dataset,) = _declared(tmp_path, on)
    assert _left_to_provider(dataset, environment) is lifted
    (off,) = _declared(tmp_path, DATABASE)
    assert _left_to_provider(off, environment) is False


def test_the_names_are_the_kernels_own() -> None:
    from dotmac_kernel.api_documentation import PRODUCTION, classify_environment

    assert all(classify_environment(name) != PRODUCTION for name in _NOT_PRODUCTION)


def test_the_sentence_is_codes_and_counts() -> None:
    manifest = {
        "engine": "postgres",
        "files": {"storages": {"s3": {"files": 2, "bytes": 20}}},
    }
    assert files_sentence(manifest) == (
        "database only; files, counted after the dump: "
        "s3 2 file(s) 20 bytes, in no backup of ours"
    )
    assert files_in_no_backup(manifest)
    odd = {"engine": "postgres", "files": {"storages": {"a b/c": {"files": 1}}}}
    assert "a b/c" not in files_sentence(odd)


def test_an_older_manifest_stays_readable_and_says_so(tmp_path: Path) -> None:
    old = {"engine": "postgres", "holds": []}
    assert files_sentence(old) == ("database only; files: not recorded in this backup")
    assert not files_in_no_backup(old)
    assert files_sentence({"engine": "volume"}) == ""
    assert files_sentence({"engine": "postgres", "files": {"storages": {}}}) == ""


def test_the_status_file_carries_the_sentence(tmp_path: Path) -> None:
    status = tmp_path / "status.json"
    write_reports(
        [DatasetHealth("primary", (), files="said", files_unbacked=True)],
        product="shop",
        environment="test",
        status_file=status,
    )
    assert json.loads(status.read_text())["files"] == {
        "primary": {"said": "said", "outside": True}
    }
    write_reports(
        [DatasetHealth("primary", ())],
        product="shop",
        environment="test",
        status_file=status,
    )
    assert "files" not in json.loads(status.read_text())


def test_no_list_file_the_artifacts_are_what_they_were(tmp_path: Path) -> None:
    """The restored rows are the list. A manifest with the new `files` fact
    verifies with the same exact set of artifacts, and so does one without it."""
    entries = []
    for role in ("globals", "dump", "catalogue"):
        data = role.encode()
        (tmp_path / role).write_bytes(data)
        entries.append(
            {
                "role": role,
                "file": role,
                "bytes": len(data),
                "digest": hashlib.sha256(data).hexdigest(),
            }
        )
    manifest = {
        "schema": SCHEMA,
        "engine": "postgres",
        "checksum": "sha256",
        "artifacts": entries,
    }
    path = tmp_path / "a.dmbackup.json"
    for fact in ({}, {"files": {"storages": {"s3": {"files": 1, "bytes": 1}}}}):
        path.write_text(json.dumps({**manifest, **fact}))
        assert verify_run(path) == []
    extra = [*entries, {**entries[0], "role": "outside-files"}]
    path.write_text(json.dumps({**manifest, "artifacts": extra}))
    assert verify_run(path) != []


VOLUME = (
    DATABASE
    + """
[[backup.datasets]]
code = "files"
kind = "volume"
retention_days = 7
[backup.datasets.files]
volume = "shop_uploads"
image = "postgres:16"
storage_code = "local_disk"
"""
)


def _volume_run(root: Path, at: int, holds: tuple[str, ...] = ()) -> None:
    folder = root / "files"
    folder.mkdir(exist_ok=True)
    (folder / "packed").write_bytes(b"x")
    (folder / f"files_1{MANIFEST_SUFFIX}").write_text(
        json.dumps(
            {
                "schema": SCHEMA,
                "engine": "volume",
                "holds": list(holds),
                "sequence": 1,
                "created_at_epoch": at,
                "artifacts": [{"role": "dump", "file": "packed", "bytes": 1}],
            }
        )
    )


@pytest.mark.parametrize(
    ("run", "covered"),
    [
        ("current", True),
        ("missing", False),
        ("held", False),
        ("late", False),
        ("cut", False),
    ],
)
def test_a_declared_volume_counts_only_with_a_current_run(
    tmp_path: Path, run: str, covered: bool
) -> None:
    datasets = _declared(tmp_path, VOLUME)
    now = 1_000_000
    if run != "missing":
        _volume_run(
            tmp_path,
            now - (200_000 if run == "late" else 60),
            ("files-shrank",) if run == "held" else (),
        )
    if run == "cut":
        (tmp_path / "files" / "packed").write_bytes(b"")
    stored: dict[str, dict[str, object]] = {
        "local_disk": {"files": 1, "bytes": 1},
        "s3": {"files": 2, "bytes": 2},
    }
    _cover(stored, datasets, tmp_path / "primary", now)
    assert stored["local_disk"].get("volume") == ("files" if covered else None)
    assert ("local_disk" in _outside(stored)) is not covered  # type: ignore[arg-type]
    assert "s3" in _outside(stored)  # type: ignore[arg-type]
    said = files_sentence({"engine": "postgres", "files": {"storages": stored}})
    assert ("volume dataset files has no current run" in said) is not covered


def test_local_files_with_no_declaration_are_outside(tmp_path: Path) -> None:
    stored: dict[str, dict[str, object]] = {"local_disk": {"files": 1, "bytes": 1}}
    _cover(stored, _declared(tmp_path, DATABASE), tmp_path / "primary", 1)
    assert _outside(stored) == {"local_disk": 1}  # type: ignore[arg-type]


def test_a_storage_code_is_a_code(tmp_path: Path) -> None:
    with pytest.raises(SpecError):
        _declared(tmp_path, VOLUME.replace('"local_disk"', '"/srv/files"'))


def _accepted_run_said(
    declared: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    holds: tuple[str, ...] = (),
) -> tuple[str, str]:
    """`backup-run` and `backup-health` on a run with a file in no backup, without
    a hold unless given: what each says of the database dataset."""
    spec = tmp_path / "backup.toml"
    spec.write_text(declared)
    root = tmp_path / "root"
    folder = root / "test" / "shop" / "primary"
    folder.mkdir(parents=True)
    manifest = {
        "schema": SCHEMA,
        "engine": "postgres",
        "holds": list(holds),
        "sequence": 1,
        "created_at_epoch": 1,
        "files": {"storages": {"s3": {"files": 1, "bytes": 1}}},
    }
    path = folder / f"primary_1{MANIFEST_SUFFIX}"
    path.write_text(json.dumps(manifest))
    order = SimpleNamespace(run_out=False, window="", not_after=None)
    monkeypatch.setattr(cli, "_standing_order", lambda *a, **k: order)
    monkeypatch.setattr(cli, "_backup_docker", lambda args: None)
    monkeypatch.setattr(cli, "_clear_rehearsals", lambda docker, folder: 0)
    monkeypatch.setattr(backup_offsite, "offsite_for", lambda *a, **k: None)
    monkeypatch.setattr(backup_health, "report_attempt", lambda *a, **k: None)
    monkeypatch.setattr(
        backup_health, "local_health", lambda code, folder: DatasetHealth(code, ())
    )
    monkeypatch.setattr(
        dataset_backup,
        "run_backup",
        lambda **k: dataset_backup.BackupRun(path, manifest),
    )
    head = ["--descriptor", str(spec)]
    tail = ["--environment", "test", "--root", str(root)]

    run = [*head, "backup-run", *tail, "--dataset", "primary", "--execute"]
    assert cli.main(run) == (cli.EXIT_HELD if holds else cli.EXIT_OK)
    ran = capsys.readouterr().out

    status = str(tmp_path / "status.json")
    cli.main([*head, "backup-health", *tail, "--status-file", status])
    checked = capsys.readouterr().out.splitlines()
    (line,) = [x for x in checked if x.startswith("backup-health shop/primary:")]
    return ran, line


def test_after_accepting_neither_complete_nor_well_is_said(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ran, checked = _accepted_run_said(VOLUME, tmp_path, monkeypatch, capsys)
    assert "database only, not the files" in ran
    assert "complete" not in ran
    assert "files not known" in checked
    assert "well" not in checked


def test_the_nightly_health_says_a_missing_storage_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, checked = _accepted_run_said(
        DATABASE, tmp_path, monkeypatch, capsys, holds=("files-outside:1",)
    )
    assert "files-not-named" in checked


def test_an_accepted_run_is_not_told_of_the_missing_code_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, checked = _accepted_run_said(DATABASE, tmp_path, monkeypatch, capsys)
    assert "files not known" in checked
    assert "files-not-named" not in checked


def test_one_file_more_after_prepare_does_not_stop_its_deploy() -> None:
    before = _good({"s3": 2})
    held, accepted = _files_hold(
        before, {"s3": 3}, {}, left_to_provider=False, files_judged=True
    )
    assert (held, accepted) == ([], {"s3": 2})


def test_the_run_after_that_deploy_holds_again() -> None:
    _, accepted = _files_hold(
        _good({"s3": 2}),
        {"s3": 3},
        {},
        left_to_provider=False,
        files_judged=True,
    )
    held, _ = _files_hold(_good(accepted), {"s3": 3}, {}, left_to_provider=False)
    assert held == ["files-outside:3"]


@pytest.mark.parametrize(
    ("text", "uploads", "said"),
    [
        (DATABASE, True, True),
        (DATABASE, False, False),
        (VOLUME, True, False),
        (VOLUME.replace('storage_code = "local_disk"', ""), True, True),
    ],
)
def test_a_missing_storage_code_is_said_early(
    tmp_path: Path, text: str, uploads: bool, said: bool
) -> None:
    assert files_not_named(_declared(tmp_path, text), uploads=uploads) is said
