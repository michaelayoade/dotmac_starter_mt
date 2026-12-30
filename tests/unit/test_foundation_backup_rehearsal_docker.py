"""What a run is allowed to say about itself, and what can be done with it.

Each test names the way the first version said something untrue. All containers
are made here and removed by their own names or their own label; data is made up.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import signal
import subprocess
import sys
import textwrap
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from dotmac_deployment_foundation import cli
from dotmac_deployment_foundation.dataset_backup import (
    Docker,
    capture_before_change,
    dataset_lock,
    manifests,
    run_backup,
    unreadable_manifests,
    verify_run,
)
from dotmac_deployment_foundation.dataset_rehearsal import (
    DATA_ONLY,
    FAILED,
    RESTORABLE,
    rehearse,
    remove_leftovers,
)
from dotmac_deployment_foundation.errors import (
    LockUnavailableError,
    PreconditionFailed,
    StepFailed,
)
from dotmac_deployment_foundation.spec import load_backup

from tests.unit.test_foundation_dataset_backup_docker import (
    DOCKER,
    IMAGE,
    REQUIRED,
    _docker,
    _psql,
    _start,
    _usable,
)

pytestmark = [
    pytest.mark.skipif(
        not REQUIRED and not _usable(),
        reason=f"run docker_images/run.sh: needs {IMAGE}",
    ),
    pytest.mark.usefixtures("signing"),
]

# Login role and database share the name of the administrator-like role, as
# Traccar's do when `server_admin` is used below.
SEED = """
CREATE ROLE shop_owner NOLOGIN;
CREATE ROLE shop_app LOGIN;
CREATE DATABASE shop OWNER shop_owner;
\\c shop
CREATE TABLE public.people (id int PRIMARY KEY);
INSERT INTO public.people SELECT generate_series(1, 2000);
CREATE TABLE public.notes (id serial, body text, extra jsonb);
INSERT INTO public.notes (body) VALUES ('plain words');
GRANT SELECT ON public.people TO shop_app;
"""


@pytest.fixture
def server() -> Iterator[str]:
    name = f"dmbk-test-{uuid.uuid4().hex[:12]}"
    try:
        _start(name)
        _psql(name, SEED)
        yield name
    finally:
        _docker("rm", "-f", "-v", name)


def _dataset(tmp_path: Path, container: str, extra: str = "", **names: str):  # type: ignore[no-untyped-def]
    path = tmp_path / "backup.toml"
    database = names.get("database", "shop")
    path.write_text(
        '[backup]\nname = "shop"\n[[backup.datasets]]\ncode = "primary"\n'
        'kind = "postgres"\nretention_days = 7\nkeep_last = 3\n'
        f'[backup.datasets.server]\ncontainer = "{container}"\n'
        f'database = "{database}"\nuser = "{names.get("user", "postgres")}"\n'
        f'not_empty = ["public.people"]\n{extra}'
    )
    return load_backup(path).dataset("primary")


def _run(tmp_path: Path, container: str, **options):  # type: ignore[no-untyped-def]
    dataset = _dataset(
        tmp_path,
        container,
        options.pop("extra", ""),
        **options.pop("names", {}),
    )
    return run_backup(
        product="shop",
        environment="test",
        dataset=dataset,
        server=dataset.server,
        docker=Docker(DOCKER),
        root=tmp_path / "runs",
        reserve_bytes=1024 * 1024,
        **options,
    )


def _folder(tmp_path: Path) -> Path:
    return tmp_path / "runs" / "test" / "shop" / "primary"


def _rehearse(tmp_path: Path, container: str, **options):  # type: ignore[no-untyped-def]
    dataset = _dataset(
        tmp_path, container, options.pop("extra", ""), **options.pop("names", {})
    )
    return rehearse(
        product="shop",
        environment="test",
        dataset=dataset,
        server=dataset.server,
        docker=Docker(DOCKER),
        root=tmp_path / "runs",
        space_dir=tmp_path,
        **options,
    )


def _rehearsal_servers(tmp_path: Path) -> list[str]:
    label = f"label=dotmac.backup.rehearsal={_folder(tmp_path).resolve()}"
    return _docker("ps", "-a", "-q", "--filter", label).stdout.split()


class _Keys:
    """Stands in for the app's own check: these key ids pass on this copy."""

    def __init__(self, *passing: str) -> None:
        self.passing = frozenset(passing)

    def passing_keys(self, **_: object) -> frozenset[str]:
        return self.passing


def _with_secrets(container: str) -> None:
    _psql(
        container,
        "\\c shop\n"
        "CREATE TABLE public.app_key_checks (key_id text PRIMARY KEY);\n"
        "INSERT INTO public.app_key_checks VALUES ('ak-1');\n"
        # No column is declared anywhere; one is inside JSON.
        "INSERT INTO public.notes (body) VALUES ('sealed:v1:ak-1:QUJD');\n"
        "INSERT INTO public.notes (extra) "
        'VALUES (\'{"router": "enc:ak-1:gAAA"}\');\n',
    )


# 1. a database no list names


def test_a_database_no_dataset_names_makes_the_run_incomplete(
    tmp_path: Path, server: str
) -> None:
    _psql(server, "CREATE DATABASE forgotten;")

    run = _run(tmp_path, server)

    assert run.holds == ("database-not-named:forgotten",)
    with pytest.raises(PreconditionFailed, match="not accepted away"):
        _run(
            tmp_path,
            server,
            accept={"database-not-named:forgotten": "x"},
            accepted_by="a person",
        )
    time.sleep(1.1)
    listed = _run(
        tmp_path,
        server,
        extra='[backup.datasets.server.not_backed_up]\nforgotten = "a scratch copy"\n',
    )
    assert listed.holds == ()


# 2. restorable only when it is true


def test_secrets_are_found_wherever_they_are_and_keys_must_pass(
    tmp_path: Path, server: str
) -> None:
    _with_secrets(server)
    run = _run(tmp_path, server)
    assert run.manifest["app_key_ids"] == ["ak-1"]

    listed = 'encrypted_columns = ["public.notes.body", "public.notes.extra"]\n'
    none = _rehearse(tmp_path, server, extra=listed)
    wrong = _rehearse(tmp_path, server, extra=listed, key_check=_Keys("ak-9"))
    right = _rehearse(tmp_path, server, extra=listed, key_check=_Keys("ak-1"))

    assert none.outcome == wrong.outcome == DATA_ONLY
    assert any(
        "public.notes.body: 1 value(s) of sealed:ak-1" in p for p in none.problems
    )
    assert any("public.notes.extra: 1 value(s) of enc:ak-1" in p for p in none.problems)
    assert (right.outcome, right.problems) == (RESTORABLE, ())


def test_values_that_name_no_key_and_clear_declared_secrets_never_pass(
    tmp_path: Path, server: str
) -> None:
    _psql(
        server,
        "\\c shop\nCREATE TABLE public.domain_settings "
        "(value_text text, is_secret boolean);\n"
        "INSERT INTO public.domain_settings VALUES ('clear-made-up', true), "
        "('enc:gAAAlegacy', false);",
    )
    _run(tmp_path, server)

    result = _rehearse(tmp_path, server, key_check=_Keys("ak-1"))

    assert result.outcome == DATA_ONLY
    text = " ".join(result.problems)
    assert "1 declared secret(s) stored without a marker" in text
    assert "enc:unnamed" in text and "clear-made-up" not in text


# 3. the Traccar shape: administrator and database share a name


def test_an_administrator_and_database_of_one_name_rehearse(tmp_path: Path) -> None:
    name = f"dmbk-test-{uuid.uuid4().hex[:12]}"
    try:
        started = _docker(
            "run", "-d", "--pull", "never", "--name", name, "--network", "none",
            "-e", "POSTGRES_HOST_AUTH_METHOD=trust",
            "-e", "POSTGRES_USER=traccar", IMAGE,
        )  # fmt: skip
        assert started.returncode == 0, started.stderr
        while _docker("exec", name, "pg_isready", "-h", "127.0.0.1").returncode:
            time.sleep(0.5)
        filled = _docker(
            "exec", "-i", name, "psql", "-v", "ON_ERROR_STOP=1", "-U", "traccar",
            input="CREATE TABLE public.people (id int); "
            "INSERT INTO public.people VALUES (1);",
        )  # fmt: skip
        assert filled.returncode == 0, filled.stderr
        names = {"database": "traccar", "user": "traccar"}
        _run(tmp_path, name, names=names)

        result = _rehearse(tmp_path, name, names=names)
    finally:
        _docker("rm", "-f", "-v", name)

    assert (result.outcome, result.problems) == (RESTORABLE, ())


# 4. time


def test_a_run_dated_in_the_future_is_refused_and_is_not_newest_by_its_name(
    tmp_path: Path, server: str
) -> None:
    future = _run(tmp_path, server, clock=lambda: time.time() + 366 * 86400)
    assert _rehearse(tmp_path, server).outcome == FAILED

    later = _run(tmp_path, server)

    assert later.holds == ("clock-went-back",)
    assert [p for p, _ in manifests(_folder(tmp_path))] == [
        future.manifest_path,
        later.manifest_path,
    ]
    # The later run is held for the clock, so it is not chosen by itself.
    assert _rehearse(tmp_path, server).outcome == FAILED
    time.sleep(1.1)
    assert _run(tmp_path, server).holds == ()
    assert _rehearse(tmp_path, server).outcome == RESTORABLE


# 5. an emptied database


def test_deleted_rows_and_a_dropped_table_hold_the_run(
    tmp_path: Path, server: str
) -> None:
    _run(tmp_path, server)
    _psql(server, "\\c shop\nDELETE FROM public.people WHERE id > 1;")
    time.sleep(1.1)
    fewer = _run(tmp_path, server)
    assert "rows-dropped:public.people" in fewer.holds
    assert "rows-dropped:total" in fewer.holds

    _psql(server, "\\c shop\nDELETE FROM public.people;")
    with pytest.raises(StepFailed, match="hold no row"):
        _run(tmp_path, server)


# 6. a stopped rehearsal


def test_a_stop_signal_removes_the_copy_and_a_kill_is_cleaned_next_time(
    tmp_path: Path, server: str
) -> None:
    _run(tmp_path, server)
    program = tmp_path / "rehearse.py"
    program.write_text(
        textwrap.dedent(
            f"""
            import sys, time
            from pathlib import Path
            from dotmac_deployment_foundation import dataset_rehearsal as r
            from dotmac_deployment_foundation.dataset_backup import Docker
            from dotmac_deployment_foundation.spec import load_backup

            def wait(*args):
                Path({str(tmp_path / "ready")!r}).write_text("1")
                time.sleep(300)

            r._compare = wait
            d = load_backup({str(tmp_path / "backup.toml")!r}).dataset("primary")
            r.rehearse(product="shop", environment="test", dataset=d,
                       server=d.server, docker=Docker({DOCKER!r}),
                       root=Path({str(tmp_path / "runs")!r}),
                       space_dir=Path({str(tmp_path)!r}))
            """
        )
    )
    bystander = f"dmbk-test-{uuid.uuid4().hex[:8]}"
    made = _docker(
        "create", "--pull", "never", "--name", bystander,
        "--label", "dotmac.backup.rehearsal=/somewhere/else", IMAGE,
    )  # fmt: skip
    assert made.returncode == 0, made.stderr
    try:
        for stop in (signal.SIGTERM, signal.SIGKILL):
            (tmp_path / "ready").unlink(missing_ok=True)
            process = subprocess.Popen(  # noqa: S603  # nosec B603
                [sys.executable, str(program)],
                env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
            )
            deadline = time.monotonic() + 120
            while not (tmp_path / "ready").exists():
                assert process.poll() is None and time.monotonic() < deadline
                time.sleep(0.2)
            assert _rehearsal_servers(tmp_path)
            process.send_signal(stop)
            process.wait(60)
            if stop == signal.SIGKILL:
                assert _rehearsal_servers(tmp_path)
                with open(tmp_path / "log", "wb") as log:
                    remove_leftovers(
                        Docker(DOCKER), _folder(tmp_path), log, locked=False
                    )
            assert _rehearsal_servers(tmp_path) == []
        assert _docker("inspect", bystander).returncode == 0
    finally:
        _docker("rm", "-f", "-v", bystander)


# 8. onto a new, empty server


def test_a_restore_onto_a_new_server_sets_passwords_without_printing_them(
    tmp_path: Path, server: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _run(tmp_path, server)
    new = f"dmbk-test-{uuid.uuid4().hex[:12]}"
    try:
        _start(new)
        _dataset(tmp_path, new)
        secrets_dir = tmp_path / "secrets"
        arguments = [
            "--descriptor", str(tmp_path / "backup.toml"), "backup-restore",
            "--dataset", "primary", "--environment", "test",
            "--root", str(tmp_path / "runs"), "--docker-bin", DOCKER,
            "--secrets-dir", str(secrets_dir),
        ]  # fmt: skip
        assert cli.main(arguments) == 0 and not secrets_dir.exists()

        assert cli.main([*arguments, "--execute"]) == 0
        printed = capsys.readouterr()

        password = (secrets_dir / "shop_app").read_text()
        assert password not in printed.out + printed.err
        assert (secrets_dir / "shop_app").stat().st_mode & 0o777 == 0o600
        assert [p.name for p in secrets_dir.iterdir()] == ["shop_app"]
        # Over TCP with a password, which is how the app signs in.
        _docker(
            "exec", new, "sed", "-i", "/^host/s/trust$/scram-sha-256/",
            "/var/lib/postgresql/data/pg_hba.conf",
        )  # fmt: skip
        _docker("exec", "-u", "postgres", new, "pg_ctl", "reload",
                "-D", "/var/lib/postgresql/data")  # fmt: skip
        signed_in = _docker(
            "exec", "-e", f"PGPASSWORD={password}", new, "psql", "-h", "127.0.0.1",
            "-U", "shop_app", "-d", "shop", "-Atc", "SELECT count(*) FROM people",
        )  # fmt: skip
        assert signed_in.stdout.strip() == "2000", signed_in.stderr
        assert cli.main([*arguments, "--execute"]) == 1
        assert "already exists and is not empty" in capsys.readouterr().err
    finally:
        _docker("rm", "-f", "-v", new)


# the deploy engine's one call


def test_capture_before_change_locks_holds_and_refuses(
    tmp_path: Path, server: str
) -> None:
    dataset = _dataset(tmp_path, server)
    options = {
        "product": "shop",
        "environment": "test",
        "datasets": [dataset],
        "servers": {"primary": dataset.server},
        "docker": Docker(DOCKER),
        "root": tmp_path / "runs",
        "reserve_bytes": 1024 * 1024,
    }
    with capture_before_change(**options) as runs:  # type: ignore[arg-type]
        assert verify_run(runs[0].manifest_path) == []
        with pytest.raises(LockUnavailableError), dataset_lock(_folder(tmp_path)):
            pass

    _psql(server, "CREATE DATABASE forgotten;")
    time.sleep(1.1)
    with pytest.raises(StepFailed, match="database-not-named:forgotten"):
        with capture_before_change(**options):  # type: ignore[arg-type]
            raise AssertionError("the block must not be entered")


# the should-fix points


def test_a_damaged_manifest_does_not_stop_backups_but_holds_them(
    tmp_path: Path, server: str
) -> None:
    first = _run(tmp_path, server)
    first.manifest_path.write_text("{")
    time.sleep(1.1)

    run = _run(tmp_path, server)

    assert run.holds == ("unreadable-manifest",)
    assert unreadable_manifests(_folder(tmp_path)) == [first.manifest_path.name]


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        (
            "\\c shop\nCREATE EXTENSION postgres_fdw;\n"
            "CREATE SERVER far FOREIGN DATA WRAPPER postgres_fdw;\n"
            "CREATE USER MAPPING FOR postgres SERVER far "
            "OPTIONS (password 'made-up');",
            "holds a password",
        ),
        (
            "CREATE TABLESPACE extra LOCATION '/tmp/ts';",
            "tablespaces",
        ),
    ],
)
def test_what_could_not_be_kept_or_restored_is_refused(
    tmp_path: Path, server: str, sql: str, message: str
) -> None:
    made = _docker("exec", "-u", "postgres", server, "mkdir", "/tmp/ts")  # noqa: S108  # nosec B108
    assert made.returncode == 0, made.stderr
    _psql(server, sql)

    with pytest.raises(StepFailed, match=message):
        _run(tmp_path, server)

    assert not list(_folder(tmp_path).glob("*.dump*"))


def test_a_folder_it_did_not_make_is_left_alone(tmp_path: Path, server: str) -> None:
    (tmp_path / "runs").mkdir(mode=0o755)
    (tmp_path / "runs" / "somebody-else").write_text("x")

    with pytest.raises(PreconditionFailed, match="not made by this tool"):
        _run(tmp_path, server)

    assert (tmp_path / "runs").stat().st_mode & 0o777 == 0o755


def test_the_record_names_the_files_it_rehearsed(tmp_path: Path, server: str) -> None:
    run = _run(tmp_path, server)
    _rehearse(tmp_path, server)

    record = json.loads(next(_folder(tmp_path).glob("*.rehearsal.json")).read_text())

    assert (
        record["manifest_sha256"]
        == hashlib.sha256(run.manifest_path.read_bytes()).hexdigest()
    )
    path, _ = run.artifact("dump")
    path.write_bytes(path.read_bytes()[:-7])
    assert _rehearse(tmp_path, server).outcome == FAILED
    record = json.loads(next(_folder(tmp_path).glob("*.rehearsal.json")).read_text())
    assert record["outcome"] == "failed"


def test_a_missing_role_and_a_changed_right_fail(tmp_path: Path, server: str) -> None:
    run = _run(tmp_path, server)
    for role, change in (
        (
            "catalogue",
            lambda text: text + b"\nmember|a|b|f",
        ),
        (
            "globals",
            lambda text: b"".join(
                line for line in text.splitlines(True) if b"shop_app" not in line
            ),
        ),
    ):
        path, entry = run.artifact(role)
        data = gzip.compress(change(gzip.decompress(path.read_bytes())))
        path.write_bytes(data)
        entry["bytes"] = len(data)
        entry["digest"] = hashlib.sha256(data).hexdigest()
        run.manifest_path.write_text(json.dumps(run.manifest))

        assert _rehearse(tmp_path, server).outcome == FAILED
    assert _rehearsal_servers(tmp_path) == []
