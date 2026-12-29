"""MongoDB runs against a real mongo 4.4 server, through the tool's own commands.

Generated data only. Skips where Docker or the image is not present.
"""

from __future__ import annotations

import gzip
import json
import shutil
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from dotmac_deployment_foundation import backup_receiver, cli
from dotmac_deployment_foundation.spec import SpecError, load_backup

from tests.unit import foundation_backup_age as ages
from tests.unit.test_foundation_dataset_backup_docker import DOCKER, _docker

IMAGE = "mongo:4.4"
# Characters that break careless quoting, in YAML, shell and JavaScript.
PASSWORD = "gen\"erated \\ $pass 'word"
LOGIN = f'db.getSiblingDB("admin").auth("genieacs", {json.dumps(PASSWORD)});'
SEED = """
var g = db.getSiblingDB("genieacs");
for (var i = 0; i < 40; i++) { g.devices.insert({_id: "d" + i, n: i}); }
g.devices.createIndex({n: 1}, {unique: true});
g.cache.createIndex({expire: 1}, {expireAfterSeconds: 0});
g.cache.insert({_id: "old", expire: new Date(Date.now() + 3600000)});
g.presets.insert({_id: "p", weight: 1});
g.createView("seen", "devices", []);
db.getSiblingDB("other").things.insert({a: 1});
"""


def _missing() -> str:
    """Why these tests cannot run here; empty when they can."""
    if not DOCKER:  # shutil.which("docker") found no program
        return "there is no docker program"

    def answers(*argv: str) -> bool:
        done = subprocess.run(  # noqa: S603
            [DOCKER, *argv], capture_output=True, check=False
        )
        return done.returncode == 0

    if not answers("version"):
        return "the docker daemon does not answer"
    if not answers("image", "inspect", IMAGE):
        return f"docker does not hold the image {IMAGE}"
    return ""


MISSING = _missing()
pytestmark = [
    pytest.mark.skipif(bool(MISSING), reason=f"run docker_images/run.sh: {MISSING}"),
    pytest.mark.usefixtures("signing"),
]


class Acs:
    def __init__(self, tmp_path: Path) -> None:
        self.name = f"dmbk-test-mongo-{uuid.uuid4().hex[:8]}"
        self.fresh = f"{self.name}-new"
        self.root = tmp_path / "root"
        self.tmp = tmp_path
        self.spec = tmp_path / "backup.toml"
        self.declare(self.name)

    def declare(self, container: str) -> None:
        self.spec.write_text(
            '[backup]\nname = "genieacs"\n[[backup.datasets]]\ncode = "primary"\n'
            'kind = "mongodb"\nretention_days = 1\nkeep_last = 2\n'
            f'[backup.datasets.server]\ncontainer = "{container}"\n'
            'database = "genieacs"\nnot_empty = ["genieacs.devices"]\n'
        )

    def start(self, name: str) -> None:
        _docker(
            "run", "-d", "--pull", "never", "--network", "none", "--name", name,
            "-e", "MONGO_INITDB_ROOT_USERNAME=genieacs",
            "-e", f"MONGO_INITDB_ROOT_PASSWORD={PASSWORD}", IMAGE,
        )  # fmt: skip
        deadline = time.monotonic() + 120
        while True:
            time.sleep(1)
            # Only the final server accepts TCP from the loopback address
            # after the first-start one has gone.
            logs = subprocess.run(  # noqa: S603
                [str(DOCKER), "logs", name], capture_output=True, check=False
            )
            if b"MongoDB init process complete" in logs.stdout + logs.stderr:
                try:
                    self.js("1", name=name)
                    return
                except subprocess.CalledProcessError:
                    pass
            assert time.monotonic() < deadline, "mongo did not start"

    def js(self, script: str, *, name: str = "") -> str:
        done = subprocess.run(  # noqa: S603
            [
                str(DOCKER),
                "exec",
                "-i",
                name or self.name,
                "mongo",
                "--quiet",
                "--norc",
                "mongodb://127.0.0.1/admin",
                "--eval",
                LOGIN + script,
            ],  # fmt: skip
            capture_output=True,
            check=True,
        )
        return done.stdout.decode()

    def run(self, command: str, *more: str) -> int:
        return cli.main(
            ["-f", str(self.spec), command, "--root", str(self.root),
             "--dataset", "primary",
             "--docker-bin", str(DOCKER),
             "--environment", "production", "--execute", *more]
        )  # fmt: skip

    def folder(self) -> Path:
        return self.root / "production" / "genieacs" / "primary"

    def manifests(self) -> list[dict[str, object]]:
        found = sorted(self.folder().glob("*.dmbackup.json"))
        return sorted(
            (json.loads(p.read_text()) for p in found), key=lambda m: m["sequence"]
        )

    def rehearsal(self) -> dict[str, object]:
        newest = sorted(self.folder().glob("*.rehearsal.json"))[-1]
        return json.loads(newest.read_text())


@pytest.fixture
def acs(tmp_path: Path) -> Iterator[Acs]:
    shop = Acs(tmp_path)
    try:
        shop.start(shop.name)
        shop.js(SEED)
        yield shop
    finally:
        for name in (shop.name, shop.fresh):
            subprocess.run(  # noqa: S603
                [str(DOCKER), "rm", "-f", "-v", name], capture_output=True, check=False
            )


def test_a_run_is_taken_rehearsed_and_restored(acs: Acs, capsys) -> None:
    assert acs.run("backup-run", "--reserve-mb", "0") == 0
    assert "not one single moment" in capsys.readouterr().out
    manifest = acs.manifests()[-1]
    assert manifest["one_moment"] is False
    assert manifest["holds"] == []
    assert manifest["rows"]["genieacs.devices"] == 40
    assert manifest["rows"]["other.things"] == 1
    assert "genieacs.seen" not in manifest["rows"]
    assert manifest["expiring"] == ["genieacs.cache"]
    assert {a["role"] for a in manifest["artifacts"]} == {"dump", "catalogue"}
    for path in acs.folder().iterdir():
        assert path.stat().st_mode & 0o777 == 0o600, path.name
        opener = gzip.open if path.name.endswith(".gz") else open
        with opener(path, "rb") as handle:
            assert PASSWORD.encode() not in handle.read(), path.name

    assert acs.run("backup-rehearse") == 0
    assert "not one single moment" in capsys.readouterr().out
    assert acs.rehearsal()["outcome"] == "restorable", acs.rehearsal()

    # Never back onto the server the run came from.
    capsys.readouterr()
    assert acs.run("backup-restore", "--secrets-dir", str(acs.tmp / "s")) != 0
    assert "the run was taken from" in "".join(capsys.readouterr())

    acs.start(acs.fresh)
    acs.declare(acs.fresh)
    assert acs.run("backup-restore", "--secrets-dir", str(acs.tmp / "s")) == 0
    said = acs.js(
        'var g = db.getSiblingDB("genieacs");'
        "print(g.devices.countDocuments({}));"
        "print(g.devices.getIndexes().length);",
        name=acs.fresh,
    )
    assert said.split()[-2:] == ["40", "2"]
    # A second restore onto the now filled server is refused.
    capsys.readouterr()
    assert acs.run("backup-restore", "--secrets-dir", str(acs.tmp / "s")) != 0
    assert "only onto a new one" in "".join(capsys.readouterr())


def test_a_run_goes_to_the_second_place_and_a_lost_server_is_restored_from_it(
    acs: Acs, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not ages.available():
        pytest.skip(f"run docker_images/run.sh: needs {ages.IMAGE}")
    keys = ages.tools()
    opening = ("--identity-file", str(keys.main.identity))
    monkeypatch.setattr("dotmac_deployment_foundation.backup_age.AGE_BIN", keys.age)
    far = (sys.executable, "-I", backup_receiver.__file__, "serve")
    login = " ".join((*far, str(acs.tmp / "far"), "production/genieacs"))
    monkeypatch.setenv("FAR", login)
    monkeypatch.setenv("FAR_RESTORE", f"{login} --restore")
    acs.spec.write_text(
        acs.spec.read_text().replace(
            "keep_last = 2\n", 'keep_last = 2\noffsite = "FAR"\n' + keys.setting
        )
    )
    assert acs.run("backup-run", "--reserve-mb", "0") == 0
    assert list((acs.tmp / "far").rglob("*.archive.gz.age"))
    assert not list((acs.tmp / "far").rglob("*.gz"))
    assert acs.run("backup-rehearse", "--from-offsite", *opening) == 0

    shutil.rmtree(acs.root)
    acs.start(acs.fresh)
    acs.spec.write_text(acs.spec.read_text().replace(acs.name, acs.fresh))
    onto = ("--from-offsite", "--secrets-dir", str(acs.tmp / "s"))
    assert acs.run("backup-restore", *onto, *opening) == 0
    said = acs.js(
        'print(db.getSiblingDB("genieacs").devices.countDocuments({}));',
        name=acs.fresh,
    )
    assert said.split()[-1] == "40"


def test_a_lost_stored_file_part_and_a_sealed_value_are_not_restorable(
    acs: Acs,
) -> None:
    acs.js(
        'var g = db.getSiblingDB("genieacs");'
        'g.fs.files.insert({_id: "fw", length: 10, chunkSize: 4});'
        'g.fs.chunks.insert({files_id: "fw", n: 0});'
    )
    assert acs.run("backup-run", "--reserve-mb", "0") == 0
    acs.run("backup-rehearse")
    assert acs.rehearsal()["outcome"] == "failed"
    assert "lack parts" in " ".join(acs.rehearsal()["problems"])

    acs.js(
        'var g = db.getSiblingDB("genieacs"); g.fs.files.drop(); g.fs.chunks.drop();'
        'g.config.insert({_id: "k", deep: [{v: "sealed:v1:k1:abc"}]});'
    )
    time.sleep(1)
    assert acs.run("backup-run", "--reserve-mb", "0") == 0
    acs.run("backup-rehearse")
    assert acs.rehearsal()["outcome"] == "secrets-not-recoverable"


@pytest.mark.parametrize(
    "value",
    ["gAAAA" + "A" * 70, '{"secret": "gAAAA' + "A" * 70 + '"}'],
    ids=["alone", "inside-json-text"],
)
def test_a_bare_encrypted_value_is_not_restorable(acs: Acs, value: str) -> None:
    acs.js(
        'db.getSiblingDB("genieacs").config.insert('
        f"{{_id: 'k', v: {json.dumps(value)}}});"
    )
    assert acs.run("backup-run", "--reserve-mb", "0") == 0
    acs.run("backup-rehearse")
    assert acs.rehearsal()["outcome"] == "secrets-not-recoverable"


def test_a_collapse_is_held_and_an_emptied_collection_refused(acs: Acs) -> None:
    assert acs.run("backup-run", "--reserve-mb", "0") == 0
    time.sleep(1)
    acs.js('db.getSiblingDB("genieacs").devices.remove({n: {$gt: 2}});')
    assert acs.run("backup-run", "--reserve-mb", "0") == cli.EXIT_HELD
    assert "rows-dropped:genieacs.devices" in acs.manifests()[-1]["holds"]
    time.sleep(1)
    acs.js('db.getSiblingDB("genieacs").devices.remove({});')
    assert acs.run("backup-run", "--reserve-mb", "0") != 0
    assert len(acs.manifests()) == 2


def test_the_declaration_needs_a_server_and_a_collection_that_must_hold(
    tmp_path: Path,
) -> None:
    spec = tmp_path / "backup.toml"
    head = (
        '[backup]\nname = "genieacs"\n[[backup.datasets]]\ncode = "primary"\n'
        'kind = "mongodb"\nretention_days = 1\nmaterial = "none"\n'
    )
    for tail in (
        "",
        '[backup.datasets.server]\ncontainer = "c"\ndatabase = "d"\n',
        '[backup.datasets.server]\ncontainer = "c"\ndatabase = "d"\n'
        'not_empty = ["nodot"]\n',
    ):
        spec.write_text(head + tail)
        with pytest.raises(SpecError):
            load_backup(spec)
