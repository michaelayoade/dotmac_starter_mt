"""The build review's findings, through the command line alone.

Only the commands and the descriptor are used, so this file also runs against
the version that was reviewed (`dcf20f366`), where each test fails: that is what
shows these tests can fail. Containers are made here and removed by name or by
this run's own rehearsal label. All data is made up.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from dotmac_deployment_foundation import cli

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

SEED = """
CREATE DATABASE shop;
\\c shop
CREATE TABLE public.people (id int PRIMARY KEY);
INSERT INTO public.people SELECT generate_series(1, 3000);
CREATE TABLE public.notes (id serial, body text, extra jsonb);
INSERT INTO public.notes (body) VALUES ('plain words');
"""


class Shop:
    def __init__(self, tmp_path: Path, container: str) -> None:
        self.tmp = tmp_path
        self.container = container
        self.product = f"shop{uuid.uuid4().hex[:8]}"
        self.describe()

    def describe(self, user: str = "postgres", database: str = "shop") -> None:
        (self.tmp / "backup.toml").write_text(
            f'[backup]\nname = "{self.product}"\n[[backup.datasets]]\n'
            'code = "primary"\nkind = "postgres"\nretention_days = 7\n'
            "keep_last = 3\n[backup.datasets.server]\n"
            f'container = "{self.container}"\ndatabase = "{database}"\n'
            f'user = "{user}"\nnot_empty = ["public.people"]\n'
        )

    def arguments(self, command: str, *extra: str) -> list[str]:
        return [
            "--descriptor", str(self.tmp / "backup.toml"), command,
            "--dataset", "primary", "--environment", "test",
            "--root", str(self.tmp / "runs"), "--docker-bin", DOCKER,
            "--execute", *extra,
        ]  # fmt: skip

    def run(self) -> int:
        time.sleep(1.1)
        return cli.main(self.arguments("backup-run", "--reserve-mb", "1"))

    def rehearse(self) -> int:
        return cli.main(self.arguments("backup-rehearse"))

    @property
    def folder(self) -> Path:
        return self.tmp / "runs" / "test" / self.product / "primary"

    def servers(self) -> list[str]:
        """Rehearsal servers of this shop, under either version's label."""
        listed = _docker(
            "ps", "-a", "--filter", "label=dotmac.backup.rehearsal",
            "--format", '{{.ID}} {{.Label "dotmac.backup.rehearsal"}}',
        ).stdout.splitlines()  # fmt: skip
        return [line.split()[0] for line in listed if self.product in line]


@pytest.fixture
def shop(tmp_path: Path) -> Iterator[Shop]:
    name = f"dmbk-test-{uuid.uuid4().hex[:12]}"
    made = None
    try:
        _start(name)
        _psql(name, SEED)
        made = Shop(tmp_path, name)
        yield made
    finally:
        if made is not None:
            for server in made.servers():
                _docker("rm", "-f", "-v", server)
        _docker("rm", "-f", "-v", name)


def test_m1_a_database_nobody_named_is_not_complete(
    shop: Shop, capsys: pytest.CaptureFixture[str]
) -> None:
    _psql(shop.container, "CREATE DATABASE forgotten;")

    assert shop.run() != 0
    said = capsys.readouterr()
    assert "forgotten" in said.out + said.err


@pytest.mark.parametrize(
    "lost",
    [
        "INSERT INTO public.notes (body) VALUES ('enc:gone:gAAAmadeup');",
        "INSERT INTO public.notes (extra) "
        'VALUES (\'{"router": "sealed:v1:gone:QUJD"}\');',
    ],
    ids=["a column nobody listed", "inside JSON"],
)
def test_m2_a_secret_without_its_key_is_not_restorable(shop: Shop, lost: str) -> None:
    _psql(shop.container, f"\\c shop\n{lost}")
    shop.run()

    assert shop.rehearse() != 0


def test_m3_an_administrator_and_database_of_one_name_rehearse(
    tmp_path: Path,
) -> None:
    name = f"dmbk-test-{uuid.uuid4().hex[:12]}"
    made = None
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
        made = Shop(tmp_path, name)
        made.describe(user="traccar", database="traccar")
        assert made.run() == 0

        assert made.rehearse() == 0
    finally:
        _docker("rm", "-f", "-v", name)


def test_m4_a_run_dated_in_the_future_is_not_called_restorable(shop: Shop) -> None:
    assert shop.run() == 0
    # What a wrong clock leaves behind: a run stamped a year ahead.
    for path in list(shop.folder.glob("primary_*")):
        later = path.name.replace("primary_20", "primary_21", 1)
        if path.name.endswith(".dmbackup.json"):
            data = json.loads(path.read_text())
            data["created_at_epoch"] += 366 * 86400
            for entry in data["artifacts"]:
                entry["file"] = entry["file"].replace("primary_20", "primary_21", 1)
            path.write_text(json.dumps(data))
        path.rename(path.with_name(later))

    assert shop.rehearse() != 0


def test_m5_an_emptied_table_is_not_an_ordinary_night(shop: Shop) -> None:
    assert shop.run() == 0
    _psql(shop.container, "\\c shop\nDELETE FROM public.people WHERE id > 1;")

    assert shop.run() != 0


def test_m6_a_stopped_rehearsal_leaves_no_copy_running(shop: Shop) -> None:
    assert shop.run() == 0
    _psql(shop.container, "\\c shop\nDELETE FROM public.people WHERE id > 2999;")
    process = subprocess.Popen(  # noqa: S603  # nosec B603
        [
            sys.executable,
            "-m",
            "dotmac_deployment_foundation.cli",
            *shop.arguments("backup-rehearse"),
        ],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
    )
    deadline = time.monotonic() + 90
    while not shop.servers():
        assert process.poll() is None and time.monotonic() < deadline
        time.sleep(0.1)

    process.send_signal(signal.SIGTERM)
    process.wait(90)

    assert shop.servers() == []


def test_m8_a_run_can_be_restored_onto_a_new_server(shop: Shop) -> None:
    assert shop.run() == 0
    new = f"dmbk-test-{uuid.uuid4().hex[:12]}"
    try:
        _start(new)
        source, shop.container = shop.container, new
        shop.describe()
        shop.container = source
        try:
            status = cli.main(
                shop.arguments(
                    "backup-restore", "--secrets-dir", str(shop.tmp / "secrets")
                )
            )
        except SystemExit as refused:  # no such command
            status = refused.code
        assert status == 0
        count = _docker(
            "exec", new, "psql", "-U", "postgres", "-d", "shop", "-Atc",
            "SELECT count(*) FROM public.people",
        )  # fmt: skip
        assert count.stdout.strip() == "3000"
    finally:
        _docker("rm", "-f", "-v", new)
