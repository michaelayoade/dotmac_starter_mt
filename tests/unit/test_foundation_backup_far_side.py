"""The second review's findings about the far side and the alarm, without Docker.

The receiver is run as its own program, as the forced command runs it. All data
is made up.
"""

from __future__ import annotations

import hashlib
import json
import os
import resource
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotmac_deployment_foundation import (
    backup_health,
    backup_receiver,
    cli,
    dataset_backup,
)
from dotmac_deployment_foundation.backup_health import (
    backup_is_well,
    write_reports,
)
from dotmac_deployment_foundation.backup_offsite import Offsite, send_pending
from dotmac_deployment_foundation.errors import StepFailed

from tests.unit import foundation_backup_age as ages
from tests.unit.foundation_backup_orders import Orders

DATASET = "test/shop/primary"
DAY = 86400


def _receiver(*arguments: str, data: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(  # noqa: S603  # nosec B603
        [sys.executable, "-I", backup_receiver.__file__, *arguments],
        input=data,
        capture_output=True,
        timeout=60,
        check=False,
        env={k: v for k, v in os.environ.items() if k != "SSH_ORIGINAL_COMMAND"},
    )


AGE = b"age-encryption.org/v1\n"


def _put(root: Path, name: str, data: bytes, *limits: str):  # type: ignore[no-untyped-def]
    if name.endswith(".age"):
        closing = f"{len(data)} {hashlib.sha256(data).hexdigest()}\n".encode()
        return _receiver(
            "serve", str(root), "test/shop", *limits, "put-stream",
            f"{DATASET}/{name}",
            data=len(data).to_bytes(4, "big") + data + bytes(4) + closing,
        )  # fmt: skip
    return _receiver(
        "serve", str(root), "test/shop", *limits, "put", f"{DATASET}/{name}",
        str(len(data)), hashlib.sha256(data).hexdigest(), data=data,
    )  # fmt: skip


def _manifest(stem: str, data: bytes, sequence: int, *, file: str = "") -> bytes:
    return json.dumps(
        {
            "schema": "dotmac.foundation.backup.v1",
            "engine": "postgres",
            "created_at_epoch": int(time.time()),
            "sequence": sequence,
            "holds": [],
            "system_identifier": "1",
            "checksum": "sha256",
            "artifacts": [
                {
                    "role": "dump",
                    "file": file or f"{stem}.dump",
                    "bytes": len(data),
                    "digest": hashlib.sha256(data).hexdigest(),
                }
            ],
        }
    ).encode()


def _send(root: Path, stem: str, sequence: int) -> bytes:
    data = AGE + stem.encode()
    manifest = _manifest(stem, data, sequence, file=f"{stem}.dump.age")
    assert _put(root, f"{stem}.dump.age", data).returncode == 0
    assert _put(root, f"{stem}.dmbackup.json", manifest).returncode == 0
    return manifest


def _prove(root: Path, stem: str, manifest: bytes, outcome: str, *limits: str):  # type: ignore[no-untyped-def]
    record = json.dumps(
        {
            "outcome": outcome,
            "run": stem,
            "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
        }
    ).encode()
    return _put(root, f"{stem}.1.a.rehearsal.json", record, *limits)


def _kept(root: Path) -> set[str]:
    return {p.name for p in root.rglob("*.dmbackup.json")}


def _age(root: Path, days: int) -> None:
    then = time.time() - days * DAY
    for path in root.rglob("*"):
        os.utime(path, (then, then))


def test_the_newest_proved_run_is_never_removed(tmp_path: Path) -> None:
    proved = _send(tmp_path, "primary_1", 1)
    assert (
        _prove(tmp_path, "primary_1", proved, "restorable", "--restore").returncode == 0
    )
    for number in (2, 3, 4):
        time.sleep(0.02)
        later = _send(tmp_path, f"primary_{number}", number)
        _prove(tmp_path, f"primary_{number}", later, "failed", "--restore")
    for path in tmp_path.rglob("primary_*"):
        index = int(path.name.split(".")[0].split("_")[1])
        then = time.time() - (30 - index) * DAY
        os.utime(path, (then, then))

    done = _receiver(
        "prune", str(tmp_path), "--keep-days", "7", "--keep-last", "1", "--execute"
    )

    assert done.returncode == 0, done.stderr
    assert _kept(tmp_path) == {"primary_1.dmbackup.json", "primary_4.dmbackup.json"}


def test_a_manifest_cannot_name_another_runs_files(tmp_path: Path) -> None:
    _send(tmp_path, "primary_1", 1)
    theirs = AGE + b"primary_1"

    made_up = _manifest("primary_0", theirs, 0, file="primary_1.dump.age")
    done = _put(tmp_path, "primary_0.dmbackup.json", made_up)

    assert done.returncode != 0 and b"another run" in done.stderr


def test_the_nightly_login_reaches_one_product_and_reads_nothing_back(
    tmp_path: Path,
) -> None:
    manifest = _send(tmp_path, "primary_1", 1)

    def ask(*request: str, limits: tuple[str, ...] = ()):  # type: ignore[no-untyped-def]
        return _receiver("serve", str(tmp_path), "test/shop", *limits, *request)

    assert ask("get", f"{DATASET}/primary_1.dump.age").returncode != 0
    refused = ask("get", f"{DATASET}/primary_1.dmbackup.json")
    assert refused.returncode != 0 and refused.stdout == b""
    listed = json.loads(ask("list", DATASET).stdout)["files"]
    facts = listed["primary_1.dmbackup.json"]["record"]
    assert facts["sha256"] == hashlib.sha256(manifest).hexdigest()
    assert set(facts) == {"created_at_epoch", "holds", "artifacts", "sha256"}
    assert ask("list", "test/other/primary").returncode != 0
    assert _prove(tmp_path, "primary_1", manifest, "restorable").returncode != 0
    restore = ("--restore",)
    read = ask("get", f"{DATASET}/primary_1.dump.age", limits=restore)
    assert read.stdout == AGE + b"primary_1"
    assert _put(tmp_path, "primary_2.dump.age", AGE, "--restore").returncode != 0


def test_a_product_has_a_limit_of_its_own(tmp_path: Path) -> None:
    data = AGE + b"x" * 38
    limit = ("--max-bytes", "100")
    assert _put(tmp_path, "primary_1.dump.age", data, *limit).returncode == 0

    done = _put(tmp_path, "primary_2.dump.age", data, *limit)

    assert done.returncode != 0 and b"limit" in done.stderr


def _prune(root: Path, *more: str) -> subprocess.CompletedProcess[bytes]:
    return _receiver("prune", str(root), "--keep-days", "90", "--keep-last", "1", *more)


def test_files_no_record_names_go_after_a_day_and_never_beside_an_unreadable_one(
    tmp_path: Path,
) -> None:
    _send(tmp_path, "primary_1", 1)
    for name in ("primary_1.aa.dump.age", "primary_2.bb.dump.age"):
        assert _put(tmp_path, name, AGE + b"left").returncode == 0
    kept = lambda: sorted(p.name for p in tmp_path.rglob("*.age"))  # noqa: E731
    before = kept()

    assert _prune(tmp_path, "--execute").returncode == 0
    assert kept() == before  # younger than a day
    _age(tmp_path, 2)
    assert _prune(tmp_path).returncode == 0
    assert kept() == before  # not asked to act
    [record] = tmp_path.rglob("primary_1.dmbackup.json")
    good = record.read_bytes()
    record.write_bytes(b"{")

    assert _prune(tmp_path, "--execute").returncode == 0
    assert kept() == ["primary_1.aa.dump.age", "primary_1.dump.age"]

    record.write_bytes(good)
    assert _prune(tmp_path, "--execute").returncode == 0
    assert kept() == ["primary_1.dump.age"]


def _local_run(folder: Path, stem: str, sequence: int, *, at: float) -> None:
    data = stem.encode()
    manifest = json.loads(_manifest(stem, data, sequence))
    manifest["created_at_epoch"] = int(at)
    manifest["artifacts"] = []
    manifest["dataset"] = "primary"
    for role in ("globals", "dump", "catalogue"):
        (folder / f"{stem}.{role}").write_bytes(data)
        manifest["artifacts"].append(
            {
                "role": role,
                "file": f"{stem}.{role}",
                "bytes": len(data),
                "digest": hashlib.sha256(data).hexdigest(),
            }
        )
    (folder / f"{stem}.dmbackup.json").write_text(json.dumps(manifest))


@pytest.mark.skipif(not ages.available(), reason=f"needs docker and {ages.IMAGE}")
def test_a_refused_run_does_not_stop_the_later_ones(tmp_path: Path) -> None:
    folder, far = tmp_path / "local", tmp_path / "far"
    folder.mkdir()
    far.mkdir()
    # A wrong clock: the far side refuses this one for a year.
    _local_run(folder, "primary_1", 1, at=time.time() + 366 * DAY)
    _local_run(folder, "primary_2", 2, at=time.time())
    argv = (sys.executable, "-I", backup_receiver.__file__, "serve", str(far))
    keys = ages.tools()
    offsite = Offsite(
        (*argv, "test/shop"),
        DATASET,
        timeout_seconds=60,
        recipients=(keys.main.recipient,),
        age=keys.age,
    )

    with pytest.raises(StepFailed, match="primary_1"):
        send_pending(folder, offsite)

    assert _kept(far) == {"primary_2.dmbackup.json"}


def _declaration(tmp_path: Path) -> list[str]:
    spec = tmp_path / "backup.toml"
    spec.write_text(
        '[backup]\nname = "shop"\n[[backup.datasets]]\ncode = "primary"\n'
        'kind = "postgres"\nretention_days = 7\n[backup.datasets.server]\n'
        'container = "c"\ndatabase = "shop"\nnot_empty = ["public.people"]\n'
    )
    return [
        "--descriptor", str(spec), "backup-health", "--environment", "test",
        "--status-file", str(tmp_path / "status.json"),
        "--metrics-file", str(tmp_path / "backup.prom"),
    ]  # fmt: skip


def test_a_check_that_dies_does_not_leave_the_last_good_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    command = _declaration(tmp_path)
    status = tmp_path / "status.json"
    write_reports(
        [backup_health.DatasetHealth("primary", ())],
        product="shop",
        environment="test",
        status_file=status,
        metrics_file=tmp_path / "backup.prom",
    )
    assert backup_is_well(status)

    def die(*args: object, **kwargs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("dotmac_deployment_foundation.backup_offsite.offsite_for", die)
    with pytest.raises(KeyboardInterrupt):
        cli.main(command)

    assert not backup_is_well(status)
    assert "dotmac_backup_ok{" in (tmp_path / "backup.prom").read_text()


def test_the_alarm_rules_fire_on_bad_stale_and_missing_figures(tmp_path: Path) -> None:
    rules = tmp_path / "rules.yml"

    cli.main([*_declaration(tmp_path), "--rules-file", str(rules)])

    text = rules.read_text()
    assert "dotmac_backup_ok{" in text and "== 0" in text
    assert "time() - dotmac_backup_checked_timestamp_seconds" in text
    assert "absent(dotmac_backup_checked_timestamp_seconds{" in text


def test_a_nightly_run_is_not_late_minutes_after_a_day(tmp_path: Path) -> None:
    from dotmac_deployment_foundation.spec import load_backup

    _declaration(tmp_path)
    dataset = load_backup(tmp_path / "backup.toml").dataset("primary")
    _send(tmp_path / "far", "primary_1", 1)
    _age(tmp_path / "far", 0)
    path = next((tmp_path / "far").rglob("*.dmbackup.json"))
    then = time.time() - DAY - 600
    os.utime(path, (then, then))
    argv = (sys.executable, "-I", backup_receiver.__file__, "serve")
    offsite = Offsite((*argv, str(tmp_path / "far"), "test/shop"), DATASET, 60)

    with open(tmp_path / "log", "wb") as log:
        health = backup_health.assess(dataset, offsite, log)

    assert "late" not in health.problems and "offsite-proof:missing" in health.problems


@pytest.mark.skipif(not ages.available(), reason=f"needs docker and {ages.IMAGE}")
def test_five_refused_nights_do_not_fill_the_second_place_for_good(
    tmp_path: Path,
) -> None:
    folder, far = tmp_path / "local", tmp_path / "far"
    folder.mkdir()
    far.mkdir()
    keys = ages.tools()
    argv = (sys.executable, "-I", backup_receiver.__file__, "serve", str(far))
    offsite = Offsite(
        (*argv, "test/shop", "--max-bytes", "6000"),
        DATASET,
        timeout_seconds=60,
        recipients=(keys.main.recipient,),
        age=keys.age,
    )
    # The far side refuses the record: dated a year ahead.
    _local_run(folder, "primary_1", 1, at=time.time() + 366 * DAY)
    for _night in range(5):
        with pytest.raises(StepFailed):
            send_pending(folder, offsite)
    record = json.loads((folder / "primary_1.dmbackup.json").read_text())
    record["created_at_epoch"] = int(time.time())
    (folder / "primary_1.dmbackup.json").write_text(json.dumps(record))
    with pytest.raises(StepFailed, match="exit 1"):
        send_pending(folder, offsite)  # full of what the refused nights left
    _age(far, 2)

    assert _prune(far, "--execute").returncode == 0
    assert send_pending(folder, offsite) == ["primary_1"]


@pytest.mark.parametrize(
    "names",
    [[5], ["primary_1.gone.dump.age"], [], ["../x"]],
    ids=["number", "absent", "none", "path"],
)
def test_a_record_that_names_something_odd_removes_nothing(
    tmp_path: Path, names: list[object]
) -> None:
    _send(tmp_path, "primary_1", 1)
    assert (
        _put(
            tmp_path, "primary_1.aa.dump.age", b"age-encryption.org/v1\nleft"
        ).returncode
        == 0
    )
    _age(tmp_path, 2)
    kept = sorted(p.name for p in tmp_path.rglob("*.age"))
    [record] = tmp_path.rglob("primary_1.dmbackup.json")
    record.write_text(json.dumps({"artifacts": [{"file": n} for n in names]}))

    assert _prune(tmp_path, "--execute").returncode == 0
    assert sorted(p.name for p in tmp_path.rglob("*.age")) == kept


@pytest.mark.parametrize(
    "mode",
    [0o000, 0o500, 0o400, 0o600],
    ids=["no-rights", "unwritable", "list-only", "no-search"],
)
def test_a_run_folder_without_rights_is_named_and_the_rest_is_pruned(
    tmp_path: Path, mode: int
) -> None:
    if os.geteuid() == 0:
        pytest.skip("root is not held back by rights")
    _send(tmp_path, "primary_1", 1)
    _send(tmp_path, "primary_2", 2)
    for name in ("primary_1.aa.dump.age", "primary_2.bb.dump.age"):
        assert _put(tmp_path, name, b"age-encryption.org/v1\nleft").returncode == 0
    _age(tmp_path, 2)
    [first] = tmp_path.rglob("primary_1.dmbackup.json")
    first.parent.chmod(mode)
    try:
        done = _prune(tmp_path, "--execute")
    finally:
        first.parent.chmod(0o700)

    assert done.returncode == 1
    assert b"primary_1: skipped" in done.stderr
    assert not list(tmp_path.rglob("primary_2.bb.dump.age"))


def test_keys_without_a_second_place_fail_the_night_after_the_local_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = tmp_path / "backup.toml"
    spec.write_text(
        '[backup]\nname = "shop"\n[[backup.datasets]]\ncode = "primary"\n'
        'kind = "postgres"\nretention_days = 7\n'
        f'offsite_recipients = ["age1{"q" * 58}"]\n[backup.datasets.server]\n'
        'container = "c"\ndatabase = "shop"\nnot_empty = ["public.people"]\n'
    )
    made: list[str] = []
    order = Orders(tmp_path / "orders", monkeypatch).signed()

    def run(*, after, **_):  # type: ignore[no-untyped-def]
        made.append("local")
        after(None)
        return SimpleNamespace(holds=[], manifest_path=tmp_path, manifest={})

    monkeypatch.setattr(dataset_backup, "run_backup", run)
    monkeypatch.setattr(cli, "_backup_docker", lambda args: None)
    monkeypatch.setattr(cli, "_clear_rehearsals", lambda docker, folder: [])

    status = cli.main(
        [
            "--descriptor", str(spec), "backup-run", "--dataset", "primary",
            "--environment", "test",
            "--root", str(tmp_path / "root"), "--execute",
            "--authorization", order,
        ]
    )  # fmt: skip

    said = capsys.readouterr()
    assert made == ["local"] and status != 0
    assert "not copied: offsite_recipients" in said.out + said.err


def test_prune_removes_nothing_through_a_link(tmp_path: Path) -> None:
    store, elsewhere = tmp_path / "store", tmp_path / "elsewhere"
    _send(store, "primary_1", 1)
    elsewhere.mkdir()
    receipt = elsewhere / "receipt.sig"
    receipt.write_bytes(b"made up")
    dataset = store / DATASET
    linked_run = dataset / "primary_9"
    linked_run.symlink_to(elsewhere, target_is_directory=True)
    linked_file = dataset / "primary_1" / "receipt.sig"
    linked_file.symlink_to(receipt)
    then = time.time() - 2 * DAY
    for path in (receipt, linked_file):
        os.utime(path, (then, then))

    done = _prune(store, "--execute")

    assert done.returncode == 1, done.stderr
    assert b"primary_9: skipped, a link" in done.stderr
    assert receipt.read_bytes() == b"made up"
    assert linked_file.is_symlink()
    assert sorted(p.name for p in elsewhere.iterdir()) == ["receipt.sig"]


def _rehearsal(folder: Path, name: str, at: str) -> None:
    (folder / f"{name}{backup_health.REHEARSAL_SUFFIX}").write_text(
        f'{{"run": "{name}", "outcome": "restorable", "at_epoch": {at}}}'
    )


def test_an_endless_time_is_no_proof(tmp_path: Path) -> None:
    _rehearsal(tmp_path, "primary_2", "Infinity")
    assert backup_health._local_proof(tmp_path) is None

    _rehearsal(tmp_path, "primary_1", "100")
    proof = backup_health._local_proof(tmp_path)

    assert proof is not None and proof["run"] == "primary_1"


def test_an_endless_time_read_back_is_unreadable(tmp_path: Path) -> None:
    from dotmac_deployment_foundation.spec import load_backup

    _declaration(tmp_path)
    dataset = load_backup(tmp_path / "backup.toml").dataset("primary")
    proof = {"run": "primary_1", "outcome": "restorable", "at_epoch": float("inf")}
    record = {
        "outcome": "ok",
        "step": "",
        "leftovers": False,
        "free_bytes": 1,
        "wanted_bytes": 0,
        "local_proof": proof,
    }
    listed = {f"1-a{backup_health.ATTEMPT_SUFFIX}": {"received": 1, "record": record}}
    offsite = SimpleNamespace(survey=lambda log: (time.time(), listed, 1))

    with open(tmp_path / "log", "wb") as log:
        health = backup_health.assess(dataset, offsite, log)  # type: ignore[arg-type]

    assert health.problems == ("unreadable",)


def test_an_old_run_behind_a_link_is_left_whole(tmp_path: Path) -> None:
    store, elsewhere = tmp_path / "store", tmp_path / "elsewhere"
    _send(tmp_path / "other", "primary_1", 1)
    (tmp_path / "other" / DATASET / "primary_1").rename(elsewhere)
    for number in (2, 3):
        _send(store, f"primary_{number}", number)
        time.sleep(0.02)
    (store / DATASET / "primary_1").symlink_to(elsewhere, target_is_directory=True)
    then = time.time() - 200 * DAY
    for path in elsewhere.iterdir():
        os.utime(path, (then, then))
    before = sorted(p.name for p in elsewhere.iterdir())

    done = _prune(store, "--execute")

    assert done.returncode == 1, done.stderr
    assert b"primary_1: skipped, a link" in done.stderr
    assert sorted(p.name for p in elsewhere.iterdir()) == before


@pytest.mark.parametrize("target", ["unreadable", "gone"])
def test_a_newest_run_behind_a_link_keeps_every_older_run(
    tmp_path: Path, target: str
) -> None:
    if os.geteuid() == 0:
        pytest.skip("root reads every folder")
    store, elsewhere = tmp_path / "store", tmp_path / "elsewhere"
    for number in (1, 2):
        _send(store, f"primary_{number}", number)
        time.sleep(0.02)
    _age(store, 200)
    _send(store, "primary_3", 3)
    newest = store / DATASET / "primary_3"
    record = newest / "primary_3.dmbackup.json"
    record.write_text(json.dumps({**json.loads(record.read_text()), "holds": ["x"]}))
    newest.rename(elsewhere)
    newest.symlink_to(elsewhere, target_is_directory=True)
    if target == "gone":
        elsewhere.rename(tmp_path / "unmounted")
    else:
        elsewhere.chmod(0o000)

    try:
        done = _prune(store, "--execute")
    finally:
        if target == "unreadable":
            elsewhere.chmod(0o700)

    assert done.returncode == 1, done.stderr
    assert b"primary_3: skipped, a link" in done.stderr
    assert _kept(store) >= {"primary_1.dmbackup.json", "primary_2.dmbackup.json"}


def test_a_linked_attempts_folder_keeps_its_reports(tmp_path: Path) -> None:
    store, elsewhere = tmp_path / "store", tmp_path / "elsewhere"
    for number in (1, 2):
        _send(store, f"primary_{number}", number)
        time.sleep(0.02)
    elsewhere.mkdir()
    for name in ("1-a", "2-a"):
        (elsewhere / f"{name}{backup_health.ATTEMPT_SUFFIX}").write_text("{}")
    _age(elsewhere, 200)
    _age(store, 200)
    (store / DATASET / "attempts").symlink_to(elsewhere, target_is_directory=True)

    done = _prune(store, "--execute")

    assert done.returncode == 1, done.stderr
    assert b"attempts: skipped, a link" in done.stderr
    assert len(list(elsewhere.iterdir())) == 2
    # The attempts folder holds no run, so it keeps no run from being removed.
    assert _kept(store) == {"primary_2.dmbackup.json"}


@pytest.mark.parametrize("level", ["root", "app"])
def test_a_link_above_the_dataset_folder_works_as_before(
    tmp_path: Path, level: str
) -> None:
    real = tmp_path / "real"
    for number in (1, 2):
        _send(real, f"primary_{number}", number)
        time.sleep(0.02)
    _age(real, 200)
    if level == "root":
        store = tmp_path / "store"
        store.symlink_to(real, target_is_directory=True)
    else:
        store = real
        app = real / "test" / "shop"
        app.rename(tmp_path / "shop")
        app.symlink_to(tmp_path / "shop", target_is_directory=True)

    done = _prune(store, "--execute")

    assert done.returncode == 0, done.stderr
    assert _kept(tmp_path) == {"primary_2.dmbackup.json"}


def _order_report(root: Path, number: int, end: int | None) -> None:
    record: dict[str, object] = {"outcome": "ok", "at_epoch": number}
    if end is not None:
        record["order_not_after"] = end
    name = f"{number}-{number:08x}.attempt.json"
    assert _put(root, name, json.dumps(record).encode()).returncode == 0
    time.sleep(0.02)


def _three_old_runs(root: Path) -> None:
    for number in (1, 2, 3):
        _send(root, f"primary_{number}", number)
        time.sleep(0.02)
    assert _put(root, "primary_9.aa.dump.age", AGE + b"left").returncode == 0
    _age(root, 200)


def _held(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file() and p.name != ".lock"
    }


def test_the_second_place_removes_nothing_once_the_order_ended(
    tmp_path: Path,
) -> None:
    _three_old_runs(tmp_path)
    _order_report(tmp_path, 1, 1000)
    # A later report that says nothing about an order does not lift the hold.
    _order_report(tmp_path, 2, None)
    for path in tmp_path.rglob("*.attempt.json"):
        then = time.time() - 100 * DAY + int(path.name[0])
        os.utime(path, (then, then))
    before = _held(tmp_path)

    done = _prune(tmp_path, "--execute")

    assert done.returncode == 0 and b"order ended" in done.stdout
    assert _held(tmp_path) == before

    # A new order: the next night's report, and the clean-up goes on by itself.
    _order_report(tmp_path, 3, int(time.time()) + 90 * DAY)
    assert _prune(tmp_path, "--execute").returncode == 0
    left = sorted(p.name for p in tmp_path.rglob("*.dump.age"))
    assert left == ["primary_3.dump.age"]


def test_an_unreadable_report_removes_nothing(tmp_path: Path) -> None:
    _three_old_runs(tmp_path)
    assert _put(tmp_path, "1-aaaaaaaa.attempt.json", b"not json").returncode == 0
    before = _held(tmp_path)
    assert _prune(tmp_path, "--execute").returncode == 0
    assert _held(tmp_path) == before


def test_a_write_the_disk_refuses_leaves_the_backups_there(tmp_path: Path) -> None:
    """A file size limit stands for the full disk: the system refuses the write
    half way, as it does when no room is left."""
    _send(tmp_path, "primary_1", 1)
    before = _held(tmp_path)
    data = AGE + b"x" * 200_000

    def small() -> None:
        resource.setrlimit(resource.RLIMIT_FSIZE, (65536, 65536))

    closing = f"{len(data)} {hashlib.sha256(data).hexdigest()}\n".encode()
    done = subprocess.run(  # noqa: S603  # nosec B603
        [
            sys.executable, "-I", backup_receiver.__file__, "serve", str(tmp_path),
            "test/shop", "put-stream", f"{DATASET}/primary_2.dump.age",
        ],
        input=len(data).to_bytes(4, "big") + data + bytes(4) + closing,
        capture_output=True,
        timeout=60,
        check=False,
        preexec_fn=small,
        env={k: v for k, v in os.environ.items() if k != "SSH_ORIGINAL_COMMAND"},
    )  # fmt: skip

    assert done.returncode != 0
    assert _held(tmp_path) == before


def test_the_space_alarm_counts_the_products_own_limit(tmp_path: Path) -> None:
    _send(tmp_path, "primary_1", 1)
    done = _receiver(
        "serve", str(tmp_path), "test/shop", "--max-bytes", "5000", "list", DATASET
    )
    assert done.returncode == 0, done.stderr
    used = sum(len(data) for data in _held(tmp_path).values())
    assert json.loads(done.stdout)["free_bytes"] == 5000 - used


def test_the_second_place_counts_a_later_run_as_the_time(tmp_path: Path) -> None:
    """Its own clock reads before the end; a run it holds is dated after it."""
    _three_old_runs(tmp_path)
    _order_report(tmp_path, 1, int(time.time()) + DAY)
    newest = next(tmp_path.rglob("primary_3.dmbackup.json"))
    manifest = json.loads(newest.read_text())
    manifest["created_at_epoch"] = int(time.time()) + 2 * DAY
    newest.write_text(json.dumps(manifest))
    before = _held(tmp_path)
    done = _prune(tmp_path, "--execute")
    assert done.returncode == 0 and b"order ended" in done.stdout
    assert _held(tmp_path) == before
