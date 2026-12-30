"""A volume of files in the shared backup: the table, the read back, the guards."""

from __future__ import annotations

import gzip
import hashlib
import io
import sys
import tarfile
from pathlib import Path

import pytest
from dotmac_deployment_foundation import volume_backup
from dotmac_deployment_foundation.app.config import load_environment, load_server
from dotmac_deployment_foundation.cli import main
from dotmac_deployment_foundation.dataset_backup import BackupRun, Docker
from dotmac_deployment_foundation.errors import (
    PreconditionFailed,
    SpecError,
    StepFailed,
)
from dotmac_deployment_foundation.spec import load_backup

TABLE = """
[backup]
name = "shop"
[[backup.datasets]]
code = "files"
kind = "volume"
retention_days = 7
keep_last = 3
[backup.datasets.files]
volume = "shop_uploads"
image = "postgres:16"
"""


def _dataset(tmp_path: Path, text: str = TABLE):  # type: ignore[no-untyped-def]
    path = tmp_path / "backup.toml"
    path.write_text(text)
    return load_backup(path).dataset("files")


def _run(tmp_path: Path, packed: bytes, listed: bytes) -> dict[str, Path]:
    with tarfile.open(tmp_path / "f.tar.gz", "w:gz") as archive:
        member = tarfile.TarInfo("./a")
        member.size = len(packed)
        archive.addfile(member, io.BytesIO(packed))
    line = f"{hashlib.sha256(listed).hexdigest()}  ./a\n"
    (tmp_path / "f.files.gz").write_bytes(gzip.compress(line.encode()))
    return {"dump": tmp_path / "f.tar.gz", "catalogue": tmp_path / "f.files.gz"}


def test_the_table_names_a_volume_and_an_image(tmp_path: Path) -> None:
    source = _dataset(tmp_path).volume
    assert (source.volume, source.image) == ("shop_uploads", "postgres:16")


def test_a_path_is_not_a_volume(tmp_path: Path) -> None:
    with pytest.raises(SpecError):
        _dataset(tmp_path, TABLE.replace('"shop_uploads"', '"/srv/uploads"'))


OF_THE_ROLES = TABLE.replace('volume = "shop_uploads"', 'role_volume = "files"')


@pytest.mark.parametrize(
    "said",
    [
        'role_volume = "files"\nvolume = "shop_uploads"',
        'role_volume = "/srv/uploads"',
        'role_volume = ""',
    ],
)
def test_a_volume_is_named_in_one_way(tmp_path: Path, said: str) -> None:
    with pytest.raises(SpecError):
        _dataset(tmp_path, TABLE.replace('volume = "shop_uploads"', said))


PROJECTS = ("shop-live-web-a", "shop-live-web-b", "shop-live-work")

_DOCKER = """#!{python}
import hashlib, json, sys, tarfile
said, files = sys.argv[1:], {files!r}
running, volumes = {running!r}, {volumes!r}
with open({asked!r}, "a") as out:
    out.write(" ".join(said) + chr(10))
if said[:2] == ["volume", "ls"]:
    print(chr(10).join(volumes))
elif said[0] == "ps":
    project = said[-1].rpartition("=")[2]
    print(chr(10).join(name for name in running if name.startswith(project)))
elif said[:2] == ["container", "inspect"]:
    mounts = [
        [{{"Type": "volume", "Name": name, "Destination": place}}
         for place, name in running[one].items()]
        for one in said[2:]
    ]
    print(json.dumps([{{"Mounts": one}} for one in mounts]))
elif "sh" in said:
    for name, digest in files.items():
        print(digest + "  ./" + name)
else:
    with tarfile.open({tar!r}, "w") as archive:
        for name in files:
            archive.add({source!r} + "/" + name, "./" + name)
    sys.stdout.buffer.write(open({tar!r}, "rb").read())
"""


def _docker(tmp_path: Path, running: dict[str, dict[str, str]]) -> tuple[Docker, Path]:
    """A program in Docker's place that answers as Docker does: which volumes
    there are, what runs and what it mounts, and the files of the one asked for."""
    source, asked = tmp_path / "source", tmp_path / "asked"
    source.mkdir()
    asked.touch()
    (source / "a").write_text("one")
    program = tmp_path / "docker"
    program.write_text(
        _DOCKER.format(
            python=sys.executable,
            files={"a": hashlib.sha256(b"one").hexdigest()},
            running=running,
            volumes=["shop-live_files", "shop_restored"],
            asked=str(asked),
            tar=str(tmp_path / "packed.tar"),
            source=str(source),
        )
    )
    program.chmod(0o700)
    return Docker(str(program)), asked


def _taken(tmp_path: Path, docker: Docker, volume: str) -> BackupRun:
    return volume_backup.run_volume_backup(
        product="shop",
        environment="shop-live",
        dataset=_dataset(tmp_path, OF_THE_ROLES),
        volume=volume,
        projects=PROJECTS,
        docker=docker,
        root=tmp_path / "backups",
        reserve_bytes=0,
    )


OLD, NEW = {"/data": "shop-live_files"}, {"/data": "shop_restored"}


@pytest.mark.parametrize(
    ("running", "volume", "held"),
    [
        ({"shop-live-web-a-1": OLD, "shop-live-work-1": OLD}, "shop-live_files", False),
        # restored: the file names the new one and the app was started again
        ({"shop-live-web-b-1": NEW, "shop-live-work-1": NEW}, "shop_restored", False),
        # the app uses the new one, the run read the old one, which is still there
        ({"shop-live-web-a-1": NEW, "shop-live-work-1": NEW}, "shop-live_files", True),
        # named in the file, and the app not started again yet
        ({"shop-live-web-a-1": OLD, "shop-live-work-1": OLD}, "shop_restored", True),
        # half of it was
        ({"shop-live-web-a-1": NEW, "shop-live-work-1": OLD}, "shop_restored", True),
        ({"shop-live-web-a-1": {}}, "shop-live_files", True),
        # another volume beside it is no fault; neither is an app that is shut
        ({"shop-live-web-a-1": {**OLD, "/more": "x"}}, "shop-live_files", False),
        ({}, "shop-live_files", False),
    ],
)
def test_a_run_of_a_volume_the_app_does_not_use_is_held(
    tmp_path: Path, running: dict[str, dict[str, str]], volume: str, held: bool
) -> None:
    docker, _ = _docker(tmp_path, running)
    run = _taken(tmp_path, docker, volume)
    assert run.holds == (("not-the-apps-volume",) if held else ())
    assert run.manifest["system_identifier"] == volume
    assert run.manifest["files"] == 1


def test_a_volume_of_the_roles_is_never_guessed(tmp_path: Path) -> None:
    docker, asked = _docker(tmp_path, {})
    with pytest.raises(PreconditionFailed, match="say its name"):
        _taken(tmp_path, docker, "")
    with pytest.raises(StepFailed, match="no volume 'shop_gone'"):
        _taken(tmp_path, docker, "shop_gone")
    assert "run" not in asked.read_text().split()


def _server(tmp_path: Path, extra: str = "", product: str = "shop") -> Path:
    folder = tmp_path / "shop-live"
    folder.mkdir()
    (folder / "environment.toml").write_text(
        f'product = "{product}"\nvalues = "v.env"\nnetwork = "n"\n'
        '[database]\ncontainer = "db"\nname = "shop"\n[web]\nports = [1001, 1002]\n'
        f'[proxy]\nfile = "{folder / "route"}"\nreload = ["true"]\n{extra}'
    )
    path = tmp_path / "server.toml"
    path.write_text(
        f'state_dir = "{tmp_path / "state"}"\ndocker = "/usr/bin/docker"\n'
        '[signer]\ncosign = ["cosign"]\nkey = "k.pub"\n'
        f'[environments]\nshop-live = "{folder}"\n'
    )
    return path


def _said(tmp_path: Path, server: Path) -> int:
    file = tmp_path / "backup.toml"
    file.write_text(OF_THE_ROLES)
    return main(
        [
            "-f",
            str(file),
            "backup-run",
            "--dataset",
            "files",
            "--environment",
            "shop-live",
            "--server",
            str(server),
            "--root",
            str(tmp_path / "backups"),
        ]
    )


@pytest.mark.parametrize(
    ("extra", "volume"),
    [
        ("", "shop-live_files"),
        ('[volumes]\nfiles = "shop_restored"\n', "shop_restored"),
    ],
)
def test_the_command_reads_the_volume_the_server_names(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], extra: str, volume: str
) -> None:
    """The same file the engine starts the app from, read at every run."""
    server = _server(tmp_path, extra)
    assert _said(tmp_path, server) == 0
    assert f"files of volume {volume}," in capsys.readouterr().out
    here = load_environment(load_server(server), "shop-live")
    assert here.volume("files") == volume
    assert (*here.web_projects, here.work_project) == PROJECTS


def test_the_command_refuses_where_the_server_does_not_say(tmp_path: Path) -> None:
    assert _said(tmp_path, tmp_path / "nowhere.toml") != 0
    assert _said(tmp_path, _server(tmp_path, product="other")) != 0


def test_a_run_is_good_only_when_every_file_reads_back(tmp_path: Path) -> None:
    assert volume_backup.read_back(_run(tmp_path, b"one", b"one")) == []
    assert volume_backup.read_back(_run(tmp_path, b"two", b"one"))
    files = _run(tmp_path, b"one", b"one")
    files["dump"].write_bytes(files["dump"].read_bytes()[:20])
    assert volume_backup.read_back(files)


def test_a_restore_takes_only_a_plain_new_volume_name(tmp_path: Path) -> None:
    with pytest.raises(PreconditionFailed, match="plain name"):
        volume_backup.restore_into_new(
            product="shop",
            environment="test",
            dataset=_dataset(tmp_path),
            docker=Docker("/usr/bin/docker"),
            into="/etc",
            run="files_20260101_000000",
            root=tmp_path,
        )


def test_a_database_with_files_in_external_storage_is_held() -> None:
    from types import SimpleNamespace

    from dotmac_deployment_foundation.dataset_backup import (
        _files_hold,
        _outside,
        _stored_files,
    )

    rows = {"mod_files.stored_files": 3}
    local = SimpleNamespace(query=lambda *a, **k: "local_disk|3|30\n")
    outside = SimpleNamespace(query=lambda *a, **k: "local_disk|1|10\ns3|2|20\n")
    found = _stored_files(local, None, rows, None, 5)  # type: ignore[arg-type]
    found["local_disk"]["volume"] = "files"
    assert _files_hold([], _outside(found), {}, left_to_provider=False) == ([], {})
    found = _stored_files(outside, None, rows, None, 5)  # type: ignore[arg-type]
    assert found["s3"] == {"files": 2, "bytes": 20}
    found["local_disk"]["volume"] = "files"
    held, _ = _files_hold([], _outside(found), {}, left_to_provider=False)
    assert held == ["files-outside:2"]


def test_files_on_the_servers_own_disk_without_a_volumes_backup_are_held() -> None:
    """No storage code is inside by its name: a file on the local disk is in a
    backup only where a volume's current run holds it."""
    from dotmac_deployment_foundation.dataset_backup import _files_hold, _outside

    stored = {"local_disk": {"files": 1, "bytes": 10}}
    held, _ = _files_hold([], _outside(stored), {}, left_to_provider=False)
    assert held == ["files-outside:1"]
    # a volume is declared for it and has no current run: still in no backup
    late = {"local_disk": {"files": 1, "bytes": 10, "declared": "files"}}
    held, _ = _files_hold([], _outside(late), {}, left_to_provider=False)
    assert held == ["files-outside:1"]
