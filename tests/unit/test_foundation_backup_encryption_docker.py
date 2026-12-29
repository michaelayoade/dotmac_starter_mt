"""The copy that leaves the server is encrypted, through the commands alone.

A database container, a far side that is the receiver run as its own program
on a folder, and Debian's `age` in a container. All data and keys are made up.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from dotmac_deployment_foundation import backup_receiver, cli

from tests.unit import foundation_backup_age as ages
from tests.unit.test_foundation_backup_review_docker import Shop
from tests.unit.test_foundation_dataset_backup_docker import (
    IMAGE,
    REQUIRED,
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

SEED = """
CREATE DATABASE shop;
\\c shop
CREATE TABLE public.people (id int PRIMARY KEY, name text);
INSERT INTO public.people
  SELECT n, 'readable-name-' || n FROM generate_series(1, 3000) n;
"""


class Copied(Shop):
    """A shop whose runs are also copied to a second place."""

    def __init__(self, tmp_path: Path, container: str) -> None:
        self.recipients = ages.tools().setting
        super().__init__(tmp_path, container)

    def describe(self, user: str = "postgres", database: str = "shop") -> None:
        super().describe(user, database)
        path = self.tmp / "backup.toml"
        path.write_text(
            path.read_text().replace(
                "keep_last = 3\n",
                f'keep_last = 3\noffsite = "FAR"\n{self.recipients}',
            )
        )

    @property
    def far(self) -> Path:
        return self.tmp / "far"

    def far_files(self, pattern: str = "*") -> list[Path]:
        return sorted(p for p in self.far.rglob(pattern) if p.is_file())

    def data_files(self) -> list[Path]:
        return [p for p in self.far_files() if not p.name.endswith((".json", ".lock"))]

    def receipt(self) -> dict:  # type: ignore[type-arg]
        [path] = self.folder.glob("*.offsite.json")
        return json.loads(path.read_text())

    def command(self, command: str, *extra: str) -> int:
        return cli.main(self.arguments(command, *extra))


@pytest.fixture(scope="module")
def database() -> Iterator[str]:
    name = f"dmbk-test-{uuid.uuid4().hex[:12]}"
    try:
        _start(name)
        _psql(name, SEED)
        yield name
    finally:
        _docker("rm", "-f", "-v", name)


@pytest.fixture
def shop(
    tmp_path: Path, database: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Copied]:
    monkeypatch.setattr(
        "dotmac_deployment_foundation.backup_age.AGE_BIN", ages.tools().age
    )
    made = Copied(tmp_path, database)
    login = " ".join(
        (sys.executable, "-I", backup_receiver.__file__, "serve", str(made.far),
         f"test/{made.product}")
    )  # fmt: skip
    monkeypatch.setenv("FAR", login)
    monkeypatch.setenv("FAR_RESTORE", f"{login} --restore")
    try:
        yield made
    finally:
        for server in made.servers():
            _docker("rm", "-f", "-v", server)


def _said(capsys: pytest.CaptureFixture[str]) -> str:
    return "".join(capsys.readouterr())


@pytest.mark.parametrize("missing", ["key", "age"])
def test_without_a_key_or_age_nothing_leaves_and_the_local_run_is_kept(
    shop: Copied,
    missing: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if missing == "key":
        shop.recipients = ""
        shop.describe()
    else:
        monkeypatch.setattr(
            "dotmac_deployment_foundation.backup_age.AGE_BIN", "/nowhere/age"
        )

    assert shop.run() != 0

    said = _said(capsys)
    assert "never sent unencrypted" in said or "ever sent unencrypted" in said
    assert len(list(shop.folder.glob("*.dmbackup.json"))) == 1
    assert not list(shop.folder.glob("*.offsite.json"))
    assert shop.data_files() == [] and shop.far_files("*.dmbackup.json") == []


def test_what_arrives_is_encrypted_and_the_run_names_its_keys(shop: Copied) -> None:
    assert shop.run() == 0

    keys = ages.tools()
    named = sorted(
        hashlib.sha256(k.recipient.encode()).hexdigest()
        for k in (keys.main, keys.spare)
    )
    receipt = shop.receipt()
    [record] = shop.far_files("*.dmbackup.json")
    assert receipt["recipients"] == named
    assert json.loads(record.read_text())["encryption"]["recipients"] == named
    assert receipt["manifest_sha256"] == hashlib.sha256(record.read_bytes()).hexdigest()
    # Readable there: nothing that names a table, a role or a row count.
    told = json.loads(record.read_text())
    assert set(told) == {
        "schema", "dataset", "run", "sequence", "created_at_epoch",
        "system_identifier", "holds", "checksum", "artifacts", "encryption",
    }  # fmt: skip
    assert {a["role"] for a in told["artifacts"]} == {
        "globals", "dump", "catalogue", "manifest",
    }  # fmt: skip
    for word in ("people", "postgres", "shop_", '"rows"'):
        assert word not in record.read_text().replace(shop.product, "")
    far = {p.name: p.read_bytes() for p in shop.data_files()}
    assert set(far) == {entry["file"] for entry in receipt["files"]}
    for entry in receipt["files"]:
        data = far[entry["file"]]
        assert data.startswith(b"age-encryption.org/v1\n")
        assert (len(data), hashlib.sha256(data).hexdigest()) == (
            entry["bytes"],
            entry["digest"],
        )
    # Nothing encrypted is written on this side.
    assert not list(shop.tmp.joinpath("runs").rglob("*.age"))


def test_a_stream_that_breaks_is_no_copy_and_the_next_run_sends_it(
    shop: Copied, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = shop.tmp / "age"
    broken.write_text("#!/bin/sh\nprintf 'age-encryption.org/v1\\nhalf'\nexit 1\n")
    broken.chmod(0o700)
    with monkeypatch.context() as patch:
        patch.setattr("dotmac_deployment_foundation.backup_age.AGE_BIN", str(broken))
        assert shop.run() != 0

    assert "encryption failed" in _said(capsys)
    assert shop.data_files() == [] and shop.far_files(".part-*") == []
    assert not list(shop.folder.glob("*.offsite.json"))

    assert shop.run() == 0
    assert len(list(shop.folder.glob("*.offsite.json"))) == 2


def test_a_run_whose_answer_was_lost_is_recognised_not_sent_twice(
    shop: Copied,
) -> None:
    assert shop.run() == 0
    before = shop.data_files()
    facts = shop.receipt()
    [receipt] = shop.folder.glob("*.offsite.json")
    receipt.unlink()

    assert shop.run() == 0

    old = json.loads(receipt.read_text())
    assert old["manifest_sha256"] == facts["manifest_sha256"]
    assert set(before) <= set(shop.data_files())
    assert len(shop.data_files()) == 2 * len(before)


def _fresh(shop: Copied) -> str:
    new = f"dmbk-test-{uuid.uuid4().hex[:12]}"
    _start(new)
    shop.container = new
    shop.describe()
    return new


def _databases(container: str) -> str:
    return _docker(
        "exec", container, "psql", "-U", "postgres", "-Atc",
        "SELECT string_agg(datname, ',' ORDER BY datname) FROM pg_database",
    ).stdout.strip()  # fmt: skip


def test_each_of_the_two_keys_restores_and_a_wrong_one_touches_nothing(
    shop: Copied, capsys: pytest.CaptureFixture[str]
) -> None:
    keys = ages.tools()
    assert shop.run() == 0
    # The rehearsal of the far copy is the owner's exercise.
    opened = ("--from-offsite", "--identity-file")
    assert shop.command("backup-rehearse", *opened, str(keys.spare.identity)) == 0
    [proof] = shop.far_files("*.rehearsal.json")
    assert set(json.loads(proof.read_text())) == {
        "outcome", "run", "manifest_sha256", "at_epoch",
    }  # fmt: skip
    source = shop.container
    new = _fresh(shop)
    try:
        onto = ("--from-offsite", "--secrets-dir", str(shop.tmp / "secrets"))
        loose = shop.tmp / "loose.key"
        shutil.copy(keys.main.identity, loose)
        loose.chmod(0o644)
        beside = shop.tmp / "runs" / "beside.key"
        shutil.copy(keys.main.identity, beside)
        beside.chmod(0o600)
        _said(capsys)
        for options, words in (
            ((), "--identity-file"),
            (("--identity-file", str(keys.other.identity)), "does not open"),
            (("--identity-file", str(shop.tmp / "absent")), "cannot be read"),
            (("--identity-file", str(loose)), "chmod 600"),
            (("--identity-file", str(beside)), "beside the backups"),
            (("--identity-file", str(shop.tmp / "backup.toml")), "chmod 600"),
        ):
            assert shop.command("backup-restore", *onto, *options) != 0
            assert words in _said(capsys), options
            assert _databases(new) == "postgres,template0,template1"
            assert not (shop.folder / ".fetched").exists()
        assert not (shop.tmp / "secrets").exists()
        beside.unlink()

        main = keys.main.identity.read_bytes()
        assert (
            shop.command(
                "backup-restore", *onto, "--identity-file", str(keys.main.identity)
            )
            == 0
        )
        assert "shop" in _databases(new)
        # The key is where it was and nothing this run wrote holds it.
        assert keys.main.identity.read_bytes() == main
        secret = [line for line in main.split() if b"SECRET-KEY" in line]
        assert secret
        said = _said(capsys)
        assert "SECRET-KEY" not in said
        for path in shop.tmp.rglob("*"):
            if path.is_file() and path != loose:
                assert secret[0] not in path.read_bytes(), path
    finally:
        _docker("rm", "-f", "-v", new)
        shop.container = source


def test_a_file_changed_at_the_second_place_stops_before_any_change(
    shop: Copied, capsys: pytest.CaptureFixture[str]
) -> None:
    keys = ages.tools()
    assert shop.run() == 0
    dump = next(p for p in shop.data_files() if ".dump." in p.name)
    dump.write_bytes(dump.read_bytes()[:-1])
    new = _fresh(shop)
    try:
        _said(capsys)
        assert (
            shop.command(
                "backup-restore", "--from-offsite", "--secrets-dir",
                str(shop.tmp / "secrets"), "--identity-file",
                str(keys.main.identity),
            )
            != 0
        )  # fmt: skip
        assert "not the file the run's record names" in _said(capsys)
        assert _databases(new) == "postgres,template0,template1"
    finally:
        _docker("rm", "-f", "-v", new)


def test_a_held_run_names_no_table_at_the_second_place(shop: Copied) -> None:
    assert shop.run() == 0
    _psql(shop.container, "\\c shop\nDELETE FROM public.people WHERE id > 1;")
    try:
        assert shop.run() != 0
        newest = shop.far_files("*.dmbackup.json")[-1].read_text()
        assert "rows-dropped" in json.loads(newest)["holds"]
        assert "people" not in newest
    finally:
        _psql(
            shop.container,
            "\\c shop\nINSERT INTO public.people SELECT n, 'readable-name-' || n "
            "FROM generate_series(2, 3000) n;",
        )


@pytest.mark.parametrize("wrong", ['["AGE-SECRET-KEY-1QQQQ"]', '"not-a-list"'])
def test_a_mistyped_key_still_takes_the_local_backup(
    shop: Copied, wrong: str, capsys: pytest.CaptureFixture[str]
) -> None:
    shop.recipients = f"offsite_recipients = {wrong}\n"
    shop.describe()

    assert shop.run() != 0

    said = _said(capsys)
    assert "not copied: offsite_recipients" in said and "SECRET-KEY" not in said
    assert len(list(shop.folder.glob("*.dmbackup.json"))) == 1
    assert shop.data_files() == []
