"""The second copy, against two throwaway containers: a database and a far side.

The far side is a container running only `backup_receiver.py`, reached by
`docker exec`, standing in for an ssh login with a forced command. Its disk is a
small tmpfs. All data is made up; every container is removed by its own name.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
import uuid
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from dotmac_deployment_foundation import backup_receiver, cli
from dotmac_deployment_foundation.backup_health import (
    assess,
    backup_is_well,
    report_attempt,
    write_reports,
)
from dotmac_deployment_foundation.backup_offsite import (
    Offsite,
    apply_retention,
    send_pending,
)
from dotmac_deployment_foundation.dataset_backup import Docker, manifests, run_backup
from dotmac_deployment_foundation.dataset_rehearsal import (
    rehearse,
    rehearse_offsite,
)
from dotmac_deployment_foundation.errors import PreconditionFailed, StepFailed
from dotmac_deployment_foundation.spec import load_backup

from tests.unit import foundation_backup_age as ages
from tests.unit.test_foundation_dataset_backup_docker import (
    DOCKER,
    IMAGE,
    REQUIRED,
    SEED,
    _docker,
    _psql,
    _start,
    _usable,
)

pytestmark = [
    pytest.mark.skipif(
        not REQUIRED and not (_usable() and ages.available()),
        reason=f"run docker_images/run.sh: needs {IMAGE} and {ages.IMAGE}",
    ),
    pytest.mark.usefixtures("signing"),
]

PREFIX = "test/shop/primary"
#: The far side needs a Python; the database image has none.
FAR_IMAGE = "python:3.12-slim"


@pytest.fixture(scope="module")
def database() -> Iterator[str]:
    name = f"dmbk-test-{uuid.uuid4().hex[:12]}"
    try:
        _start(name)
        _psql(name, SEED.replace("enc:", "plain-"))
        yield name
    finally:
        _docker("rm", "-f", "-v", name)


def _far(size: str = "64m") -> str:
    name = f"dmbk-test-far-{uuid.uuid4().hex[:12]}"
    started = _docker(
        "run",
        "-d",
        "--pull",
        "never",
        "--name",
        name,
        "--network",
        "none",
        "--tmpfs",
        f"/srv:size={size}",
        FAR_IMAGE,
        "sleep",
        "3600",
    )
    assert started.returncode == 0, started.stderr
    copied = _docker("cp", backup_receiver.__file__, f"{name}:/receiver.py")
    assert copied.returncode == 0, copied.stderr
    return name


@pytest.fixture
def far() -> Iterator[str]:
    name = _far()
    try:
        yield name
    finally:
        _docker("rm", "-f", "-v", name)


def _offsite(name: str, *, restore: bool = False) -> Offsite:
    argv = (DOCKER, "exec", "-i", name, "python3", "-I", "/receiver.py", "serve")
    limits = ("--restore",) if restore else ()
    keys = ages.tools()
    return Offsite(
        (*argv, "/srv", "test/shop", *limits),
        PREFIX,
        timeout_seconds=60,
        recipients=(keys.main.recipient, keys.spare.recipient),
        age=keys.age,
    )


def _sent(tmp_path: Path, run) -> dict:  # type: ignore[no-untyped-def]
    """The record the far side holds for a run."""
    stem = run.manifest_path.name.removesuffix(".dmbackup.json")
    return json.loads((_folder(tmp_path) / f"{stem}.offsite-record.json").read_text())


def _far_dump(tmp_path: Path, run) -> str:  # type: ignore[no-untyped-def]
    entries = _sent(tmp_path, run)["artifacts"]
    return next(a["file"] for a in entries if a["role"] == "dump")


def _far_path(name: str) -> str:
    """Where the far side keeps a file: in its run's own folder."""
    return f"/srv/{PREFIX}/{name.split('.', 1)[0]}/{name}"


def _on_far(name: str, *command: str) -> str:
    done = _docker("exec", name, *command)
    assert done.returncode == 0, done.stderr
    return done.stdout


def _names(name: str) -> list[str]:
    found = _on_far(
        name, "sh", "-c", f"find /srv/{PREFIX} -type f ! -name .lock 2>/dev/null; :"
    )
    return sorted(line.rsplit("/", 1)[-1] for line in found.split())


def _dataset(tmp_path: Path, container: str, extra: str = ""):  # type: ignore[no-untyped-def]
    path = tmp_path / "backup.toml"
    path.write_text(
        '[backup]\nname = "shop"\n[[backup.datasets]]\ncode = "primary"\n'
        'kind = "postgres"\nretention_days = 7\nkeep_last = 1\n'
        f"{extra}"
        f'[backup.datasets.server]\ncontainer = "{container}"\ndatabase = "shop"\n'
        'not_empty = ["public.people"]\n'
    )
    return load_backup(path).dataset("primary")


def _run(tmp_path: Path, container: str, offsite: Offsite | None, **options):  # type: ignore[no-untyped-def]
    dataset = _dataset(tmp_path, container)

    def send(run):  # type: ignore[no-untyped-def]
        if offsite is not None:
            send_pending(run.manifest_path.parent, offsite)

    return run_backup(
        product="shop",
        environment="test",
        dataset=dataset,
        server=dataset.server,
        docker=Docker(DOCKER),
        root=tmp_path / "runs",
        reserve_bytes=1024 * 1024,
        after=send,
        **options,
    )


def _folder(tmp_path: Path) -> Path:
    return tmp_path / "runs" / "test" / "shop" / "primary"


def _health(tmp_path: Path, container: str, far_name: str, **options):  # type: ignore[no-untyped-def]
    with open(tmp_path / "health.log", "wb") as log:
        return assess(_dataset(tmp_path, container), _offsite(far_name), log, **options)


def _receipts(tmp_path: Path) -> list[Path]:
    return list(_folder(tmp_path).glob("*.offsite.json"))


def test_a_run_arrives_whole_and_is_confirmed_by_the_far_side(
    tmp_path: Path, database: str, far: str
) -> None:
    run = _run(tmp_path, database, _offsite(far))

    local = {a["file"] for a in _sent(tmp_path, run)["artifacts"]}
    assert all(name.endswith(".age") for name in local)
    assert set(_names(far)) == local | {run.manifest_path.name}
    assert len(_receipts(tmp_path)) == 1
    listed = f"find /srv/{PREFIX} ! -name .lock -exec stat -c %a {{}} +"
    modes = _on_far(far, "sh", "-c", listed)
    assert set(modes.split()) == {"700", "600"}


def test_the_login_cannot_delete_or_overwrite(
    tmp_path: Path, database: str, far: str
) -> None:
    run = _run(tmp_path, database, _offsite(far))
    offsite = _offsite(far)
    other = tmp_path / "other"
    other.write_bytes(b"different")

    with open(tmp_path / "log", "wb") as log:
        with pytest.raises(StepFailed):
            offsite.put(other, _far_dump(tmp_path, run), log)
        for verb in (["delete", "x"], ["prune", "/srv"], ["get", "../../etc/passwd"]):
            with pytest.raises(StepFailed):
                offsite._call(verb, what="trying", log=log)

    assert len(_names(far)) == 5
    name = run.manifest_path.name
    record = _folder(tmp_path) / name.replace(".dmbackup.json", ".offsite-record.json")
    with open(tmp_path / "log2", "wb") as log:
        offsite.put(record, name, log)  # same: fine


@pytest.mark.parametrize("fault", ["full", "gone", "cut", "checksum"])
def test_a_failed_copy_keeps_the_local_run_and_is_sent_next_time(
    tmp_path: Path, database: str, fault: str
) -> None:
    name = _far("4k" if fault == "full" else "64m")
    offsite = _offsite(name)
    if fault == "gone":
        offsite = _offsite(f"{name}-not-there")
    if fault in {"cut", "checksum"}:
        # A relay that damages the stream between here and the far side.
        relay = tmp_path / "relay.py"
        change = "data[:-1]" if fault == "cut" else "data[:-1] + b'?'"
        relay.write_text(
            "import subprocess, sys\n"
            "data = sys.stdin.buffer.read()\n"
            f"data = {change} if data else data\n"
            "sys.exit(subprocess.run(sys.argv[1:], input=data).returncode)\n"
        )
        offsite = replace(offsite, argv=(sys.executable, str(relay), *offsite.argv))
    try:
        with pytest.raises(StepFailed, match="sending"):
            _run(tmp_path, database, offsite)

        assert len(manifests(_folder(tmp_path))) == 1
        assert _receipts(tmp_path) == []
        if fault in {"cut", "checksum", "full"}:
            left = _docker(
                "exec", name, "sh", "-c", f"find /srv/{PREFIX} -type f ! -name .lock"
            ).stdout
            assert "dmbackup.json" not in left and ".part" not in left

        if fault == "full":
            return
        send_pending(_folder(tmp_path), _offsite(name))
        assert len(_receipts(tmp_path)) == 1
    finally:
        _docker("rm", "-f", "-v", name)


def test_a_connection_cut_part_way_leaves_no_file_of_that_name(
    tmp_path: Path, far: str
) -> None:
    offsite = _offsite(far)
    done = _docker(
        *offsite.argv[1:],
        "put",
        f"{PREFIX}/half.attempt.json",
        "1000",
        "0" * 64,
        input="x",
    )

    assert done.returncode == 1 and "cut" in done.stderr
    assert _names(far) == []


def test_old_local_runs_go_only_when_a_newer_one_is_in_both_places(
    tmp_path: Path, database: str, far: str
) -> None:
    old = lambda: time.time() - 30 * 86400  # noqa: E731
    _run(tmp_path, database, _offsite(far), clock=old)
    _run(tmp_path, database, None)
    dataset = _dataset(tmp_path, database)
    folder = _folder(tmp_path)

    # The newest is not at the second place: nothing is removed.
    assert apply_retention(folder, dataset, needs_offsite=True) == []
    send_pending(folder, _offsite(far))

    removed = apply_retention(folder, dataset, needs_offsite=True)

    assert len(removed) == 1
    assert len(manifests(folder)) == 1
    assert not list(folder.glob(f"{removed[0]}.*"))


def test_the_far_side_prunes_by_its_own_times_and_keeps_the_newest(
    tmp_path: Path, database: str, far: str
) -> None:
    _run(tmp_path, database, _offsite(far))
    time.sleep(1.1)
    _run(tmp_path, database, _offsite(far))
    prune = ("python3", "-I", "/receiver.py", "prune", "/srv")
    limits = ("--keep-days", "7", "--keep-last", "1", "--execute")
    before = _names(far)

    # Both arrived today.
    _on_far(far, *prune, *limits)
    assert _names(far) == before
    oldest = sorted(n for n in before if n.endswith(".dmbackup.json"))[0]
    _on_far(far, "touch", "-d", "2020-01-01", _far_path(oldest))
    _on_far(far, *prune, *limits)

    left = _names(far)
    assert oldest not in left and len(left) == 5


def test_health_notices_missing_late_small_unverified_and_damaged(
    tmp_path: Path, database: str, far: str
) -> None:
    assert _health(tmp_path, database, far).problems == (
        "local-proof:missing",
        "missing",
        "offsite-proof:missing",
    )
    run = _run(tmp_path, database, _offsite(far))
    assert _health(tmp_path, database, far).problems == (
        "local-proof:missing",
        "offsite-proof:missing",
    )

    # A checker whose clock is days ahead says so; age is by the far clock.
    skewed = _health(tmp_path, database, far, clock=lambda: time.time() + 3 * 86400)
    assert "clocks-differ" in skewed.problems and "late" not in skewed.problems

    newest = _far_path(run.manifest_path.name)
    _on_far(far, "touch", "-d", "2020-01-01", newest)
    assert "late" in _health(tmp_path, database, far).problems

    dump = _far_dump(tmp_path, run)
    _on_far(far, "truncate", "-s", "10", _far_path(dump))
    assert "damaged" in _health(tmp_path, database, far).problems

    time.sleep(1.1)
    second = _run(tmp_path, database, None)
    folder = _folder(tmp_path)
    (folder / second.manifest["artifacts"][1]["file"]).write_bytes(b"x")
    for entry in second.manifest["artifacts"]:
        data = (folder / entry["file"]).read_bytes()
        entry["bytes"] = len(data)
        entry["digest"] = hashlib.sha256(data).hexdigest()
    second.manifest_path.write_text(json.dumps(second.manifest))
    send_pending(folder, _offsite(far))
    assert "too-small" in _health(tmp_path, database, far).problems

    _docker("stop", "-t", "0", far)
    assert _health(tmp_path, database, far).problems == ("unreadable",)


def test_the_far_copy_is_rehearsed_and_the_app_reads_well_until_silence(
    tmp_path: Path, database: str, far: str
) -> None:
    _run(tmp_path, database, _offsite(far))
    dataset = _dataset(tmp_path, database)

    result = rehearse_offsite(
        _offsite(far, restore=True),
        product="shop",
        environment="test",
        dataset=dataset,
        server=dataset.server,
        docker=Docker(DOCKER),
        root=tmp_path / "runs",
        space_dir=tmp_path,
        identity=ages.tools().main.identity,
    )
    # The copy opened with the key does not stand in for a local rehearsal.
    health = _health(tmp_path, database, far)
    assert (result.outcome, health.problems) == ("restorable", ("local-proof:missing",))
    rehearse(
        product="shop",
        environment="test",
        dataset=dataset,
        server=dataset.server,
        docker=Docker(DOCKER),
        root=tmp_path / "runs",
        space_dir=tmp_path,
    )
    health = _health(tmp_path, database, far, folder=_folder(tmp_path))

    assert health.problems == ()
    assert not (_folder(tmp_path) / ".fetched").exists()
    status, metrics = tmp_path / "status.json", tmp_path / "backup.prom"
    write_reports(
        [health],
        product="shop",
        environment="test",
        status_file=status,
        metrics_file=metrics,
    )
    assert backup_is_well(status)
    assert not backup_is_well(status, clock=lambda: time.time() + 7200)
    assert not backup_is_well(tmp_path / "absent.json")
    assert (
        'dotmac_backup_ok{product="shop",environment="test",dataset="primary"} 1'
        in (metrics.read_text())
    )


def test_the_commands_copy_and_report_and_an_unset_destination_fails(
    tmp_path: Path,
    database: str,
    far: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        "dotmac_deployment_foundation.backup_age.AGE_BIN", ages.tools().age
    )
    offsite_line = 'offsite = "BACKUP_OFFSITE"\n' + ages.tools().setting
    _dataset(tmp_path, database, offsite_line)
    base = ["--descriptor", str(tmp_path / "backup.toml")]
    run = [
        "backup-run",
        "--dataset",
        "primary",
        "--environment",
        "test",
        "--root",
        str(tmp_path / "runs"),
        "--docker-bin",
        DOCKER,
        "--reserve-mb",
        "1",
        "--execute",
    ]
    monkeypatch.delenv("BACKUP_OFFSITE", raising=False)
    with pytest.raises(PreconditionFailed):
        _offsite_from_cli(tmp_path, database)
    assert cli.main([*base, *run]) == 1
    monkeypatch.setenv("BACKUP_OFFSITE", " ".join(_offsite(far).argv))

    assert cli.main([*base, *run]) == 0
    assert "copied " in capsys.readouterr().out
    status = tmp_path / "status.json"
    check = ["backup-health", "--environment", "test", "--status-file", str(status)]
    assert cli.main([*base, *check]) == 1
    said = capsys.readouterr().out
    assert "local-proof:missing" in said and "offsite-proof:missing" in said
    assert not backup_is_well(status)


def _offsite_from_cli(tmp_path: Path, database: str) -> None:
    from dotmac_deployment_foundation.backup_offsite import offsite_for

    declared = 'offsite = "BACKUP_OFFSITE"\n' + ages.tools().setting
    offsite_for(
        _dataset(tmp_path, database, declared),
        product="shop",
        environment="test",
    )


def test_the_two_proofs_age_apart_and_the_nightly_run_carries_the_local_one(
    tmp_path: Path, database: str, far: str
) -> None:
    dataset = _dataset(tmp_path, database)
    folder = _folder(tmp_path)
    _run(tmp_path, database, _offsite(far))
    for proof in (
        {"server": dataset.server, "space_dir": tmp_path},
        {"server": dataset.server, "space_dir": tmp_path, "opened": True},
    ):
        options = {
            "product": "shop",
            "environment": "test",
            "dataset": dataset,
            "docker": Docker(DOCKER),
            "root": tmp_path / "runs",
            "server": proof["server"],
            "space_dir": tmp_path,
        }
        if proof.get("opened"):
            result = rehearse_offsite(
                _offsite(far, restore=True),
                identity=ages.tools().main.identity,
                **options,
            )
        else:
            result = rehearse(**options)
        assert result.outcome == "restorable"
    # A checker elsewhere learns of the local rehearsal from the nightly note.
    assert "local-proof:missing" in _health(tmp_path, database, far).problems
    report_attempt(folder, _offsite(far), outcome="ok")
    assert _health(tmp_path, database, far).problems == ()

    def later(days: int) -> tuple[str, ...]:
        then = time.time() + days * 86400
        found = _health(tmp_path, database, far, clock=lambda: then).problems
        return tuple(p for p in found if "proof" in p)

    # The far clock ages the files, so move it instead of the checker's.
    _on_far(far, "sh", "-c", f"find /srv/{PREFIX} -name '*.rehearsal.json' "
            "-exec touch -d 2020-01-01 {} +")  # fmt: skip
    assert later(0) == ("offsite-proof:late",)
