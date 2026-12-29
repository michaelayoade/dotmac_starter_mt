"""A restore onto a machine that has nothing but what the README's checklist
names: a clean folder, a new database server, the second place. Each item taken
away once refuses and says which it was.

The source server is destroyed first. The second place is the receiver run as
its own program; the trust files and the record of spent orders are redirected
into the clean folder. All data and keys are made up. The app's own keys (item
5) are a made-up key file and a stand-in for the app's image. An empty machine as
such is rehearsed by hand (README).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from dotmac_deployment_foundation import backup_order, backup_receiver, cli

from tests.unit import foundation_backup_age as ages
from tests.unit.foundation_backup_orders import Orders
from tests.unit.test_foundation_backup_review_docker import Shop
from tests.unit.test_foundation_dataset_backup_docker import (
    DOCKER,
    IMAGE,
    REQUIRED,
    _docker,
    _psql,
    _start,
    _usable,
)

pytestmark = pytest.mark.skipif(
    not REQUIRED and not (_usable() and ages.available()),
    reason=f"run docker_images/run.sh: needs {IMAGE} and {ages.IMAGE}",
)

SEED = """
CREATE DATABASE shop;
\\c shop
CREATE TABLE public.people (id int PRIMARY KEY, name text);
INSERT INTO public.people
  SELECT n, 'made-up-' || n FROM generate_series(1, 30) n;
CREATE TABLE public.app_key_checks (key_id text PRIMARY KEY);
INSERT INTO public.app_key_checks VALUES ('ak-1');
"""

#: Stands in for the app's command: its key check passes, its pause does nothing.
_APP = """#!/bin/sh
case "$1" in
  check) echo "keys pass: ak-1" ;;
  pause) exit 0 ;;
  *) exit 2 ;;
esac
"""


@dataclass
class Machine:
    """What was brought to the new machine, and nothing else."""

    folder: Path
    container: str
    options: dict[str, str]

    def restore(self, *flags: str) -> int:
        given = [part for item in self.options.items() for part in item]
        return cli.main(
            [
                "-f", str(self.folder / "backup.toml"), "backup-restore",
                "--environment", "test", "--root", str(self.folder / "runs"),
                "--from-offsite", "--secrets-dir", str(self.folder / "secrets"),
                *given, *flags, "--execute",
            ]
        )  # fmt: skip


@pytest.fixture
def app_image(tmp_path: Path) -> Iterator[str]:
    name = f"dmbk-test-app-{uuid.uuid4().hex[:8]}"
    script = tmp_path / "dotmac-app-key"
    script.write_text(_APP)
    script.chmod(0o755)
    try:
        _docker("create", "--pull", "never", "--name", name, IMAGE)
        _docker("cp", str(script), f"{name}:/usr/local/bin/dotmac-app-key")
        _docker("commit", name, f"{name}:local")
        yield f"{name}:local"
    finally:
        _docker("rm", "-f", "-v", name)
        _docker("rmi", f"{name}:local")


@pytest.fixture
def machine(
    app_image: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Iterator[Machine]:
    name = f"dmbk-test-{uuid.uuid4().hex[:12]}"
    age = ages.tools()
    try:
        # The old machine: one run at the second place, then it is gone.
        _start(name)
        _psql(name, SEED)
        (tmp_path / "old").mkdir()
        source = Shop(tmp_path / "old", name)
        spec = source.tmp / "backup.toml"
        spec.write_text(
            spec.read_text().replace(
                "keep_last = 3\n", f'keep_last = 3\noffsite = "FAR"\n{age.setting}'
            )
        )
        login = " ".join(
            (sys.executable, "-I", backup_receiver.__file__, "serve",
             str(tmp_path / "far"), f"test/{source.product}")
        )  # fmt: skip
        orders = Orders(tmp_path / "owner", monkeypatch)
        standing = orders.signed(product=source.product)
        monkeypatch.setenv("FAR", login)
        run = source.arguments("backup-run", "--reserve-mb", "1")
        assert cli.main([*run, "--age-bin", age.age, "--authorization", standing]) == 0
        _docker("rm", "-f", "-v", name)
        monkeypatch.delenv("FAR")

        # The new one: a clean folder, a new server, the items of the list.
        folder = tmp_path / "new"
        folder.mkdir()
        shutil.copy(spec, folder / "backup.toml")
        shutil.copy(age.main.identity, folder / "main.key")
        (folder / "main.key").chmod(0o600)
        (folder / "keys" / "worker").mkdir(parents=True)
        (folder / "keys" / "worker" / "worker.keys").write_text(
            json.dumps(
                {"format": "dotmac-app-worker-keys/1", "keys": [{"key_id": "ak-1"}]}
            )
        )
        shutil.copytree(orders.trust, folder / "trust")
        monkeypatch.setattr(backup_order, "TRUST_DIR", folder / "trust")
        monkeypatch.setattr(backup_order, "SPENT_DIR", folder / "spent")
        monkeypatch.setenv("FAR_RESTORE", f"{login} --restore")
        shutil.rmtree(source.tmp)
        _start(name)

        capsys.readouterr()
        listing = [
            "-f", str(folder / "backup.toml"), "backup-restore",
            "--environment", "test", "--secrets-dir", str(folder / "secrets"),
            "--list", "--from-offsite", "--docker-bin", DOCKER, "--age-bin", age.age,
        ]  # fmt: skip
        assert cli.main(listing) == 0
        listed = capsys.readouterr().out
        [kept] = re.findall(r"^primary: (\S+\.dmbackup\.json)", listed, re.M)
        [server] = re.findall(r"^primary: the server .* is (\d+)$", listed, re.M)
        signed = orders.signed(
            "restore",
            product=source.product,
            server=server,
            runs={"primary": kept},
        )
        for suffix in ("", ".sig"):
            shutil.copy(f"{signed}{suffix}", folder / f"order.json{suffix}")
        yield Machine(
            folder,
            name,
            {
                "--authorization": str(folder / "order.json"),
                "--identity-file": str(folder / "main.key"),
                "--docker-bin": DOCKER,
                "--age-bin": age.age,
                "--app-image": app_image,
                "--key-dir": str(folder / "keys"),
            },
        )
    finally:
        _docker("rm", "-f", "-v", name)


def _people(container: str) -> str:
    done = _docker(
        "exec", container, "psql", "-U", "postgres", "-d", "shop", "-Atc",
        "SELECT count(*) FROM public.people",
    )  # fmt: skip
    return done.stdout.strip() if done.returncode == 0 else "no database"


def test_the_checklist_is_enough(machine: Machine) -> None:
    assert machine.restore() == 0
    assert _people(machine.container) == "30"


def test_data_alone_is_restored_only_when_asked_for(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    del machine.options["--key-dir"]
    assert machine.restore() != 0
    assert "--data-only" in capsys.readouterr().err
    assert _people(machine.container) == "no database"

    assert machine.restore("--data-only") != 0
    assert "secrets NOT recoverable" in capsys.readouterr().err
    assert _people(machine.container) == "30"
    [record] = (machine.folder / "runs").rglob("*.restore.json")
    assert json.loads(record.read_text())["data_only"] is True


Take = Callable[[Machine, pytest.MonkeyPatch], object]


def _remove(path: str) -> Take:
    return lambda m, patch: os.unlink(m.folder / path)


def _point_away(option: str, program: str) -> Take:
    return lambda m, patch: m.options.update({option: f"/nonexistent/{program}"})


#: Item of the list -> (take it away, what the refusal has to name).
ITEMS: dict[str, tuple[Take, str]] = {
    "the order": (_remove("order.json"), "the order file"),
    "its signature": (_remove("order.json.sig"), "signature"),
    "the signers file": (_remove("trust/allowed_signers"), "allowed_signers"),
    "the revoked list": (_remove("trust/revoked_keys"), "revoked_keys"),
    "the age key": (_remove("main.key"), "opening key"),
    "the restore login": (
        lambda m, patch: patch.delenv("FAR_RESTORE"),
        "FAR_RESTORE",
    ),
    "backup.toml": (_remove("backup.toml"), "backup.toml"),
    "Docker": (_point_away("--docker-bin", "docker"), "docker"),
    "the new database server": (
        lambda m, patch: _docker("rm", "-f", "-v", m.container),
        "in container",
    ),
    "ssh-keygen": (
        lambda m, patch: patch.setattr(
            backup_order, "SSH_KEYGEN", "/nonexistent/ssh-keygen"
        ),
        "ssh-keygen",
    ),
    "age": (_point_away("--age-bin", "age"), "age"),
    "the app keys": (_remove("keys/worker/worker.keys"), "app keys"),
    "the app image": (lambda m, patch: m.options.pop("--app-image"), "--app-image"),
    "the SSH client": (
        lambda m, patch: patch.setenv("FAR_RESTORE", "/nonexistent/ssh host"),
        "/nonexistent/ssh",
    ),
}


@pytest.mark.parametrize("item", ITEMS)
def test_each_item_taken_away_refuses_and_is_named(
    item: str,
    machine: Machine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    take_away, named = ITEMS[item]
    take_away(machine, monkeypatch)
    assert machine.restore() != 0
    assert named in capsys.readouterr().err
    assert not (machine.folder / "secrets").exists()
    assert not list((machine.folder / "spent").glob("test-*"))
    if item != "the new database server":
        assert _people(machine.container) == "no database"
