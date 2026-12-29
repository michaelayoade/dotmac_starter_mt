"""A volume of files in the shared backup: the table, the read back, the guards."""

from __future__ import annotations

import gzip
import hashlib
import io
import tarfile
from pathlib import Path
from typing import IO

import pytest
from dotmac_deployment_foundation import volume_backup
from dotmac_deployment_foundation.dataset_backup import Docker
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


def test_a_volume_of_the_roles_follows_the_environment(tmp_path: Path) -> None:
    source = _dataset(tmp_path, OF_THE_ROLES).volume
    assert source.of("shop-live").volume == "shop-live_files"
    assert source.of("shop-trial").volume == "shop-trial_files"
    # one that is named keeps its name everywhere
    assert _dataset(tmp_path).volume.of("shop-live").volume == "shop_uploads"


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


def test_the_run_reads_the_volume_of_its_own_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    def exists(_docker: Docker, volume: str, _log: IO[bytes]) -> bool:
        asked.append(volume)
        return False

    monkeypatch.setattr(volume_backup, "_exists", exists)
    with pytest.raises(StepFailed, match="no volume 'shop-live_files'"):
        volume_backup.run_volume_backup(
            product="shop",
            environment="shop-live",
            dataset=_dataset(tmp_path, OF_THE_ROLES),
            docker=Docker("/usr/bin/docker"),
            root=tmp_path / "backups",
        )
    assert asked == ["shop-live_files"]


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
    held, _ = _files_hold([], _outside(found), {}, left_to_provider=False)
    assert held == ["files-outside:2"]
