"""The second place over a real SSH connection, and what the alarm sees there.

A throwaway sshd container whose backup login runs only `backup_receiver.py`.
The keys are made for this run and discarded. All data is made up.

The image is built beforehand from `alpine` with `openssh-server python3`;
`DOTMAC_SSHD_IMAGE` names it. Without it these tests are skipped.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from dotmac_deployment_foundation import backup_receiver, cli

from tests.unit import foundation_backup_age as ages
from tests.unit import test_foundation_backup_review_docker as review
from tests.unit.test_foundation_dataset_backup_docker import (
    DOCKER,
    REQUIRED,
    _docker,
    _start,
)

SSHD = os.environ.get("DOTMAC_SSHD_IMAGE", "dmbk-test-sshd:local")
SSH = "/usr/bin/ssh"
Shop = review.Shop
shop = review.shop

pytestmark = [
    pytest.mark.skipif(
        not REQUIRED
        and not (DOCKER and _docker("image", "inspect", SSHD).returncode == 0),
        reason=f"run docker_images/run.sh: needs {SSHD}",
    ),
    pytest.mark.usefixtures("signing"),
]


@dataclass
class Far:
    name: str
    command: tuple[str, ...]

    def ssh(self, *remote: str, **options):  # type: ignore[no-untyped-def]
        return subprocess.run(  # noqa: S603  # nosec B603
            [*self.command, *remote],
            capture_output=True,
            text=True,
            timeout=60,
            input=options.get("input", ""),
        )

    def sh(self, script: str) -> str:
        done = _docker("exec", self.name, "sh", "-ec", script)
        assert done.returncode == 0, done.stderr
        return done.stdout


def _keygen(path: Path) -> None:
    subprocess.run(  # noqa: S603  # nosec B603
        ["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path)],
        check=True,
    )


@pytest.fixture
def far(tmp_path: Path, shop: Shop) -> Iterator[Far]:
    name = f"dmbk-test-ssh-{uuid.uuid4().hex[:12]}"
    client, host = tmp_path / "client_key", tmp_path / "host_key"
    reader = tmp_path / "restore_key"
    _keygen(client)
    _keygen(reader)
    _keygen(host)
    try:
        started = _docker(
            "run", "-d", "--pull", "never", "--name", name,
            "-p", "127.0.0.1::22", "--tmpfs", "/srv:size=64m", SSHD,
            "sleep", "3600",
        )  # fmt: skip
        assert started.returncode == 0, started.stderr
        for source, target in (
            (Path(backup_receiver.__file__), "/opt/backup_receiver.py"),
            (host, "/etc/ssh/host_key"),
            (Path(f"{client}.pub"), "/etc/ssh/allowed"),
            (Path(f"{reader}.pub"), "/etc/ssh/reader"),
        ):
            assert _docker("cp", str(source), f"{name}:{target}").returncode == 0
        far = Far(name, ())
        far.sh(
            "adduser -D -s /bin/sh backup; sed -i 's/^backup:!/backup:*/' /etc/shadow;"
            "mkdir -p /srv/backups /srv/other; echo secret > /srv/other/theirs;"
            "chown backup /srv/backups; chmod 700 /srv/other;"
            "chmod 644 /opt/backup_receiver.py; chmod 600 /etc/ssh/host_key;"
            # The key file belongs to root: the login cannot rewrite its limits.
            "printf 'restrict,command=\"python3 -I /opt/backup_receiver.py serve "
            f'/srv/backups test/{shop.product}" %s\\n\' "$(cat /etc/ssh/allowed)"'
            " > /etc/ssh/backup.keys;"
            "printf 'restrict,command=\"python3 -I /opt/backup_receiver.py serve "
            f"/srv/backups test/{shop.product} --restore\" %s\\n' "
            '"$(cat /etc/ssh/reader)" >> /etc/ssh/backup.keys;'
            "chmod 644 /etc/ssh/backup.keys; chown root /etc/ssh/backup.keys"
        )
        daemon = _docker(
            "exec", "-d", name, "/usr/sbin/sshd", "-D", "-h", "/etc/ssh/host_key",
            "-o", "AuthorizedKeysFile=/etc/ssh/backup.keys",
            "-o", "PasswordAuthentication=no", "-o", "AllowUsers=backup",
        )  # fmt: skip
        assert daemon.returncode == 0, daemon.stderr
        port = _docker("port", name, "22").stdout.split(":")[-1].strip()
        known = tmp_path / "known_hosts"
        public = Path(f"{host}.pub").read_text().split()
        known.write_text(f"[127.0.0.1]:{port} {public[0]} {public[1]}\n")
        far.command = (
            SSH, "-F", "/dev/null", "-i", str(client), "-p", port,
            "-o", f"UserKnownHostsFile={known}", "-o", "StrictHostKeyChecking=yes",
            "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "backup@127.0.0.1",
        )  # fmt: skip
        deadline = time.monotonic() + 30
        probe = f"test/{shop.product}/primary"
        while far.ssh("list", probe).returncode:
            assert time.monotonic() < deadline, far.ssh("list", probe).stderr
            time.sleep(0.5)
        yield far
    finally:
        _docker("rm", "-f", "-v", name)


_SUMS = "cd {} && find . -type f ! -name .lock -exec sha256sum {{}} + | sort"


@pytest.fixture(autouse=True)
def _age(monkeypatch: pytest.MonkeyPatch) -> None:
    if not ages.available():
        pytest.skip(f"run docker_images/run.sh: needs {ages.IMAGE}")
    monkeypatch.setattr(
        "dotmac_deployment_foundation.backup_age.AGE_BIN", ages.tools().age
    )


def _declare_offsite(shop_: Shop) -> None:
    path = shop_.tmp / "backup.toml"
    path.write_text(
        path.read_text().replace(
            "keep_last = 3\n",
            'keep_last = 3\noffsite = "BACKUP_OFFSITE"\n' + ages.tools().setting,
        )
    )


def _health(shop_: Shop, *extra: str) -> list[str]:
    status = shop_.tmp / "status.json"
    cli.main(
        [
            "--descriptor",
            str(shop_.tmp / "backup.toml"),
            "backup-health",
            "--environment",
            "test",
            "--status-file",
            str(status),
            "--docker-bin",
            DOCKER,
            *extra,
        ]  # fmt: skip
    )
    return json.loads(status.read_text())["datasets"]["primary"]


def test_over_ssh_a_run_arrives_and_the_login_can_do_nothing_else(
    shop: Shop,
    far: Far,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BACKUP_OFFSITE", " ".join(far.command))
    _declare_offsite(shop)

    assert shop.run() == 0

    where = f"/srv/backups/test/{shop.product}/primary"
    before = far.sh(_SUMS.format(where))
    assert ".dmbackup.json" in before and ".attempt.json" in before
    name = next(n for n in before.split() if n.endswith(".dump.age")).split("/")[-1]
    path = f"test/{shop.product}/primary/{name}"
    for attempt in (
        ("rm", "-rf", "/srv/backups"),
        ("delete", path),
        ("prune", "/srv/backups"),
        ("sh", "-c", "id"),
        (f"list test/{shop.product}/primary; id",),
        ("get", "../other/theirs"),
        ("get", "/srv/other/theirs"),
        ("list", "../other/x"),
        ("list", "test/another/primary"),
        ("get", path),
        ("put", path, "3", "0" * 64),
    ):
        done = far.ssh(*attempt, input="new")
        assert done.returncode != 0, attempt
        assert "secret" not in done.stdout and "uid=" not in done.stdout
    # No shell without a command either, no file transfer, no forwarding.
    assert far.ssh().returncode != 0
    sftp = subprocess.run(  # noqa: S603  # nosec B603
        ["/usr/bin/sftp", "-F", "/dev/null",
         "-i", str(shop.tmp / "client_key"), "-P", far.command[5],
         "-o", f"UserKnownHostsFile={shop.tmp / 'known_hosts'}",
         "-o", "BatchMode=yes", "-b", "-", "backup@127.0.0.1"],
        input=f"rm {where}/{name.split('.')[0]}/{name}\n",
        capture_output=True,
        text=True,
        timeout=60,
    )  # fmt: skip
    assert sftp.returncode != 0
    forwarded = subprocess.run(  # noqa: S603  # nosec B603
        [*far.command[:-1], "-o", "ExitOnForwardFailure=yes", "-W",
         "127.0.0.1:22", far.command[-1]],
        capture_output=True,
        text=True,
        timeout=60,
    )  # fmt: skip
    assert forwarded.returncode != 0
    assert far.sh(_SUMS.format(where)) == before


def test_a_run_that_fails_every_night_is_noticed(
    shop: Shop,
    far: Far,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BACKUP_OFFSITE", " ".join(far.command))
    _declare_offsite(shop)
    assert shop.run() == 0
    assert not [p for p in _health(shop) if p.startswith("last-run-failed")]

    shop.describe(user="nobody_here")
    _declare_offsite(shop)
    assert shop.run() != 0

    assert "last-run-failed:backup" in _health(shop)
    assert "late" not in _health(shop)


def test_full_disks_on_either_side_are_reported(
    shop: Shop,
    far: Far,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BACKUP_OFFSITE", " ".join(far.command))
    _declare_offsite(shop)
    assert shop.run() == 0
    assert "far-space-low" not in _health(shop)

    far.sh("dd if=/dev/zero of=/srv/filler bs=1k count=$(($(df -k /srv | "
           "awk 'NR==2 {print $4}') - 20))")  # fmt: skip
    assert "far-space-low" in _health(shop)

    far.sh("rm /srv/filler")
    record = {
        "outcome": "ok", "step": "", "at_epoch": int(time.time()), "leftovers": 0,
        "free_bytes": 10, "wanted_bytes": 1000,
    }  # fmt: skip
    time.sleep(1.1)
    data = json.dumps(record)
    digest = hashlib.sha256(data.encode()).hexdigest()
    sent = far.ssh(
        "put", f"test/{shop.product}/primary/9-x.attempt.json", str(len(data)),
        digest, input=data,
    )  # fmt: skip
    assert sent.returncode == 0, sent.stderr
    assert "source-space-low" in _health(shop)


def test_a_copy_left_by_a_rehearsal_is_reported_and_removed(
    shop: Shop,
    far: Far,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BACKUP_OFFSITE", " ".join(far.command))
    _declare_offsite(shop)
    assert shop.run() == 0
    name = f"dmbk-test-left-{uuid.uuid4().hex[:8]}"
    label = f"dotmac.backup.rehearsal={shop.folder.resolve()}"
    made = _docker("create", "--pull", "never", "--name", name, "--label", label, SSHD)
    assert made.returncode == 0, made.stderr
    try:
        assert "rehearsal-left-a-copy" in _health(
            shop, "--root", str(shop.tmp / "runs")
        )
        assert _docker("inspect", name).returncode != 0
    finally:
        _docker("rm", "-f", "-v", name)


def test_a_lost_server_is_restored_from_the_second_place(
    shop: Shop,
    far: Far,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    nightly = " ".join(far.command)
    monkeypatch.setenv("BACKUP_OFFSITE", nightly)
    monkeypatch.setenv(
        "BACKUP_OFFSITE_RESTORE",
        nightly.replace("client_key", "restore_key"),
    )
    _declare_offsite(shop)
    assert shop.run() == 0

    shutil.rmtree(shop.tmp / "runs")
    new = f"dmbk-test-{uuid.uuid4().hex[:12]}"
    try:
        _start(new)
        source, shop.container = shop.container, new
        shop.describe()
        shop.container = source
        _declare_offsite(shop)
        status = cli.main(
            shop.arguments(
                "backup-restore",
                "--from-offsite",
                "--identity-file",
                str(ages.tools().spare.identity),
                "--secrets-dir",
                str(shop.tmp / "secrets"),
            )  # fmt: skip
        )
        assert status == 0
        count = _docker(
            "exec", new, "psql", "-U", "postgres", "-d", "shop", "-Atc",
            "SELECT count(*) FROM public.people",
        )  # fmt: skip
        assert count.stdout.strip() == "3000"
        assert not (shop.folder / ".fetched").exists()
    finally:
        _docker("rm", "-f", "-v", new)
