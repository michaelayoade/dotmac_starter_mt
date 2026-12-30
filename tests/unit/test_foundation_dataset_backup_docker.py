"""The dataset capture against a real, throwaway PostgreSQL.

Every container is made here, named for this run, and removed by that name with
its volume. All data is made up. `DOTMAC_REQUIRE_DOCKER=1` turns the skip into a
failure.
"""

from __future__ import annotations

import errno
import gzip
import json
import os
import shutil
import stat
import subprocess
import time
import uuid
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from dotmac_deployment_foundation import cli, dataset_backup
from dotmac_deployment_foundation.dataset_backup import (
    Docker,
    dataset_folder,
    dataset_lock,
    manifests,
    run_backup,
    verify_run,
)
from dotmac_deployment_foundation.errors import (
    LockUnavailableError,
    PreconditionFailed,
    StepFailed,
)
from dotmac_deployment_foundation.spec import load_backup

REQUIRED = os.environ.get("DOTMAC_REQUIRE_DOCKER") == "1"
DOCKER = shutil.which("docker") or ""
IMAGE = "postgres:16"
PLANTED = "made-up-password-for-this-test"


def _docker(*args: str, input: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603  # nosec B603
        [DOCKER, *args], input=input, capture_output=True, text=True, timeout=180
    )


def _usable() -> bool:
    return bool(DOCKER) and _docker("image", "inspect", IMAGE).returncode == 0


pytestmark = [
    pytest.mark.skipif(
        not REQUIRED and not _usable(),
        reason=f"run docker_images/run.sh: needs {IMAGE}",
    ),
    pytest.mark.usefixtures("signing"),
]

SEED = f"""
CREATE ROLE shop_owner NOLOGIN;
CREATE ROLE shop_app LOGIN PASSWORD '{PLANTED}';
CREATE DATABASE shop OWNER shop_owner;
\\c shop
CREATE TABLE public.people (id int PRIMARY KEY, tenant text NOT NULL);
ALTER TABLE public.people OWNER TO shop_owner;
ALTER TABLE public.people ENABLE ROW LEVEL SECURITY;
CREATE POLICY own ON public.people
  USING (tenant = current_setting('app.tenant', true));
GRANT SELECT ON public.people TO shop_app;
INSERT INTO public.people SELECT g, 't' || (g % 3) FROM generate_series(1, 200) g;
CREATE TABLE public.settings (id serial PRIMARY KEY, value_text text);
INSERT INTO public.settings (value_text)
  VALUES ('enc:k2026:aaaa'), ('enc:k2026:bbbb'), ('enc:cccc'), ('plain');
CREATE TABLE public.alembic_version (version_num text);
INSERT INTO public.alembic_version VALUES ('0007_made_up');
"""  # noqa: S608  # nosec B608


def _start(name: str) -> None:
    started = _docker(
        "run",
        "-d",
        "--pull",
        "never",
        "--name",
        name,
        "--network",
        "none",
        "-e",
        "POSTGRES_HOST_AUTH_METHOD=trust",
        IMAGE,
    )
    assert started.returncode == 0, started.stderr
    deadline = time.monotonic() + 90
    # TCP answers only once the first-start server has been replaced.
    while _docker("exec", name, "pg_isready", "-h", "127.0.0.1").returncode:
        assert time.monotonic() < deadline, "the test server did not start"
        time.sleep(0.5)


def _psql(name: str, sql: str) -> None:
    done = _docker(
        "exec",
        "-i",
        name,
        "psql",
        "-v",
        "ON_ERROR_STOP=1",
        "-U",
        "postgres",
        input=sql,
    )
    assert done.returncode == 0, done.stderr


@pytest.fixture(scope="module")
def server_name() -> Iterator[str]:
    name = f"dmbk-test-{uuid.uuid4().hex[:12]}"
    try:
        _start(name)
        _psql(name, SEED)
        yield name
    finally:
        _docker("rm", "-f", "-v", name)


def _document(tmp_path: Path, container: str, extra: str = "") -> Path:
    path = tmp_path / "backup.toml"
    path.write_text(
        '[backup]\nname = "shop"\n[[backup.datasets]]\ncode = "primary"\n'
        'kind = "postgres"\nretention_days = 7\nkeep_last = 3\n'
        f'[backup.datasets.server]\ncontainer = "{container}"\n'
        'database = "shop"\nnot_empty = ["public.people"]\n'
        f"{extra}"
    )
    return path


def _run(tmp_path: Path, container: str, **options):  # type: ignore[no-untyped-def]
    dataset = load_backup(_document(tmp_path, container)).dataset("primary")
    assert dataset.server is not None
    options.setdefault("server", dataset.server)
    options.setdefault("docker", Docker(DOCKER))
    options.setdefault("reserve_bytes", 1024 * 1024)
    return run_backup(
        product="shop",
        environment="test",
        dataset=dataset,
        root=tmp_path / "runs",
        **options,
    )


def _folder(tmp_path: Path) -> Path:
    return dataset_folder(tmp_path / "runs", "test", "shop", "primary")


def _left(tmp_path: Path) -> list[str]:
    """Everything a failed run left that is not its log or its marker."""
    return sorted(
        p.name
        for p in _folder(tmp_path).iterdir()
        if p.suffix not in {".log", ".FAILED"} and p.name != ".lock"
    )


def _later(seconds: int):  # type: ignore[no-untyped-def]
    return lambda: time.time() + seconds


def test_a_run_is_complete_private_and_holds_no_password(
    tmp_path: Path, server_name: str
) -> None:
    previous = os.umask(0o000)
    try:
        run = _run(tmp_path, server_name)
    finally:
        os.umask(previous)

    assert run.holds == () and verify_run(run.manifest_path) == []
    manifest = run.manifest
    assert manifest["rows"]["public.people"] == 200 and manifest["sequence"] == 1
    assert manifest["databases_in_server"] == ["shop"]
    assert manifest["image"]["id"].startswith("sha256:")
    folder = _folder(tmp_path)
    for level in (folder, folder.parent, folder.parent.parent, tmp_path / "runs"):
        assert stat.S_IMODE(level.stat().st_mode) == 0o700, level
    for path in folder.iterdir():
        assert stat.S_IMODE(path.stat().st_mode) == 0o600, path.name
    everything = b"".join(
        gzip.decompress(p.read_bytes()) if p.suffix == ".gz" else p.read_bytes()
        for p in folder.iterdir()
    )
    assert PLANTED.encode() not in everything and b"SCRAM-SHA-256$" not in everything
    globals_path, _ = run.artifact("globals")
    assert b"CREATE ROLE shop_app" in gzip.decompress(globals_path.read_bytes())
    catalogue, _ = run.artifact("catalogue")
    lines = gzip.decompress(catalogue.read_bytes()).decode().split("\n")
    assert "head|public|alembic_version|0007_made_up" in lines
    assert any(line.startswith("policy|public|people|own|") for line in lines)


@pytest.mark.parametrize("role", ["globals", "dump", "catalogue"])
def test_a_damaged_file_is_found(tmp_path: Path, server_name: str, role: str) -> None:
    run = _run(tmp_path, server_name)
    path, _ = run.artifact(role)

    path.write_bytes(path.read_bytes()[:-7])

    assert verify_run(run.manifest_path) == [
        f"{path.name} is not the file that was written"
    ]


class _Broken(Docker):
    """Real docker, with one tool made to fail in one way."""

    def __new__(cls, tool: str, fault: str):  # type: ignore[no-untyped-def]
        return object.__new__(cls)

    def __init__(self, tool: str, fault: str) -> None:
        object.__setattr__(self, "binary", DOCKER)
        object.__setattr__(self, "tool", tool)
        object.__setattr__(self, "fault", fault)

    def run(self, argv, **options):  # type: ignore[no-untyped-def, override]
        if self.tool not in argv:  # type: ignore[attr-defined]
            return super().run(argv, **options)
        fault = self.fault  # type: ignore[attr-defined]
        if fault == "disk full":
            raise OSError(errno.ENOSPC, "No space left on device")
        if fault == "killed":
            options["sink"](b"half")
            raise KeyboardInterrupt
        whole = bytearray()
        sink = options["sink"]
        super().run(argv, **{**options, "sink": whole.extend})
        sink(bytes(whole[: len(whole) // 2]))
        return None


def test_a_cut_dump_fails_the_run(tmp_path: Path, server_name: str) -> None:
    with pytest.raises(StepFailed, match="full read: pg_restore exited"):
        _run(tmp_path, server_name, docker=_Broken("pg_dump", "cut"))

    assert _left(tmp_path) == []
    assert list(_folder(tmp_path).glob("*.FAILED"))


def test_a_full_disk_leaves_nothing_that_looks_like_a_backup(
    tmp_path: Path, server_name: str
) -> None:
    with pytest.raises(StepFailed, match="dump: No space left on device"):
        _run(tmp_path, server_name, docker=_Broken("pg_dump", "disk full"))
    assert _left(tmp_path) == []

    with pytest.raises(StepFailed, match="not enough free space"):
        _run(tmp_path, server_name, reserve_bytes=1 << 62, clock=_later(5))
    assert _left(tmp_path) == []


def test_an_interrupted_run_is_removed_and_a_killed_runs_parts_go_next_time(
    tmp_path: Path, server_name: str
) -> None:
    with pytest.raises(KeyboardInterrupt):
        _run(tmp_path, server_name, docker=_Broken("pg_dump", "killed"))
    assert _left(tmp_path) == []

    # What a SIGKILL leaves: parts and no manifest.
    part = _folder(tmp_path) / "primary_20200101_000000.dump.part"
    part.write_bytes(b"half")
    run = _run(tmp_path, server_name, clock=_later(5))

    assert not part.exists()
    assert [path for path, _ in manifests(_folder(tmp_path))] == [run.manifest_path]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"container": "dmbk-test-no-such"}, "is not running"),
        ({"database": "no_such_database"}, "reading the server exited"),
        ({"user": "no_such_user"}, "reading the server exited"),
        ({"not_empty": ("public.alembic_version", "public.none")}, "exited"),
    ],
)
def test_a_server_that_cannot_be_read_fails_loudly(
    tmp_path: Path, server_name: str, change: dict[str, object], message: str
) -> None:
    server = load_backup(_document(tmp_path, server_name)).datasets[0].server
    assert server is not None

    with pytest.raises(StepFailed, match=message):
        _run(tmp_path, server_name, server=replace(server, **change))

    assert _left(tmp_path) == []


def test_an_emptied_table_fails_and_a_clear_custom_setting_is_refused(
    tmp_path: Path, server_name: str
) -> None:
    _psql(server_name, "\\c shop\nCREATE TABLE public.kept (id int);")
    server = load_backup(_document(tmp_path, server_name)).datasets[0].server
    assert server is not None
    with pytest.raises(StepFailed, match="hold no row"):
        _run(tmp_path, server_name, server=replace(server, not_empty=("public.kept",)))

    _psql(server_name, f"ALTER ROLE shop_app SET shop.token = '{PLANTED}';")
    try:
        with pytest.raises(StepFailed, match=r"shop\.token") as refused:
            _run(tmp_path, server_name, clock=_later(5))
        assert PLANTED not in str(refused.value)
        assert _left(tmp_path) == []
    finally:
        _psql(server_name, "ALTER ROLE shop_app RESET shop.token;")


def test_two_runs_at_once_the_second_fails(tmp_path: Path, server_name: str) -> None:
    with dataset_lock(_folder(tmp_path)):
        with pytest.raises(LockUnavailableError):
            _run(tmp_path, server_name)

    assert _left(tmp_path) == []


def test_a_clock_that_went_back_holds_and_accepting_starts_from_the_new_time(
    tmp_path: Path, server_name: str
) -> None:
    _run(tmp_path, server_name)

    held = _run(tmp_path, server_name, clock=_later(-3600))
    assert held.holds == ("clock-went-back",)
    accepted = _run(
        tmp_path,
        server_name,
        clock=_later(-3500),
        accept={"clock-went-back": "the clock was corrected"},
        accepted_by="a person",
    )
    assert accepted.holds == ()
    assert _run(tmp_path, server_name, clock=_later(-3400)).holds == ()


def test_a_shrunk_database_stays_held_until_that_hold_is_accepted(
    tmp_path: Path, server_name: str
) -> None:
    first = _run(tmp_path, server_name)
    # Stand in for "it used to be far bigger".
    data = json.loads(first.manifest_path.read_text())
    data["database_bytes"] *= 10
    first.manifest_path.write_text(json.dumps(data))
    for after in (5, 10):
        assert _run(tmp_path, server_name, clock=_later(after)).holds == (
            "database-shrank",
        )
    # Accepting something else accepts nothing.
    other = _run(
        tmp_path,
        server_name,
        clock=_later(15),
        accept={"server-changed": "moved"},
        accepted_by="a person",
    )
    assert other.holds == ("database-shrank",)
    with pytest.raises(PreconditionFailed, match="a person and a reason"):
        _run(tmp_path, server_name, accept={"database-shrank": "x"})

    accepted = _run(
        tmp_path,
        server_name,
        clock=_later(20),
        accept={"database-shrank": "old rows archived"},
        accepted_by="a person",
    )
    assert accepted.holds == ()
    assert accepted.manifest["accepted"] == {
        "by": "a person",
        "holds": {"database-shrank": "old rows archived"},
    }
    assert _run(tmp_path, server_name, clock=_later(25)).holds == ()


def test_another_server_under_the_same_name_is_held(
    tmp_path: Path, server_name: str
) -> None:
    _run(tmp_path, server_name)
    other = f"dmbk-test-{uuid.uuid4().hex[:12]}"
    try:
        _start(other)
        _psql(other, SEED)
        run = _run(tmp_path, other, clock=_later(5))
    finally:
        _docker("rm", "-f", "-v", other)

    assert run.holds == ("server-changed",)


def test_the_command_reads_nothing_without_execute_and_keeps_exit_codes(
    tmp_path: Path, server_name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    arguments = [
        "--descriptor",
        str(_document(tmp_path, server_name)),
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
    ]

    assert cli.main(arguments) == 0
    assert "DRY RUN" in capsys.readouterr().out
    assert not (tmp_path / "runs").exists()
    assert cli.main([*arguments, "--execute"]) == 0
    time.sleep(1.1)
    broken = _document(tmp_path, server_name, 'user = "no_such_user"\n')
    assert broken.exists()
    assert cli.main([*arguments, "--execute"]) == 1
    assert "no_such_user" not in capsys.readouterr().err


def test_a_failed_globals_capture_exits_3(
    tmp_path: Path,
    server_name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = dataset_backup.Docker.run

    def fail_globals(self, argv, **options):  # type: ignore[no-untyped-def]
        argv = [*argv, "--no-such-option"] if "pg_dumpall" in argv else argv
        return real(self, argv, **options)

    monkeypatch.setattr(dataset_backup.Docker, "run", fail_globals)
    with pytest.raises(StepFailed) as failed:
        _run(tmp_path, server_name)

    assert failed.value.exit_code == 3
    assert _left(tmp_path) == []
