"""The server half of `app init`, against a folder instead of a server."""

from __future__ import annotations

import platform
from pathlib import Path

import pytest
from dotmac_deployment_foundation.app import server_setup
from dotmac_deployment_foundation.errors import PreconditionFailed


@pytest.fixture
def places(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> server_setup.Places:
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    release = tmp_path / "os-release"
    release.write_text('ID=ubuntu\nVERSION_ID="24.04"\n')
    return server_setup.Places(
        etc=tmp_path / "etc",
        state=tmp_path / "state",
        agent=tmp_path / "opt/agent.pyz",
        engine=tmp_path / "opt/engine.pyz",
        unit=tmp_path / "unit.service",
        cosign=tmp_path / "bin/cosign",
        commands=tmp_path / "bin",
        release=release,
    )


def _wanted(tmp_path: Path, key: str = "PUBLIC") -> server_setup.Wanted:
    for name in ("a", "e", "u"):
        (tmp_path / name).write_text(name)
    (tmp_path / "k").write_text(key)
    return server_setup.Wanted(
        tmp_path / "a", tmp_path / "e", tmp_path / "u", signer_key=tmp_path / "k"
    )


def test_a_dry_run_changes_nothing(tmp_path: Path, places) -> None:  # type: ignore[no-untyped-def]
    said: list[str] = []
    server_setup.install(
        _wanted(tmp_path), execute=False, places=places, say=said.append
    )
    assert said[-1].startswith("DRY RUN") and not places.etc.exists()


def test_a_private_key_and_a_differing_file_are_refused(tmp_path: Path, places) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(PreconditionFailed, match="private key"):
        server_setup.install(
            _wanted(tmp_path, "PRIVATE KEY"), execute=False, places=places
        )
    places.engine.parent.mkdir(parents=True)
    places.engine.write_text("another")
    with pytest.raises(PreconditionFailed, match="differs"):
        server_setup.install(_wanted(tmp_path), execute=False, places=places)


def test_the_nightly_backup_status_is_part_of_the_server(
    tmp_path: Path, places
) -> None:  # type: ignore[no-untyped-def]
    said: list[str] = []
    server_setup.install(
        _wanted(tmp_path), execute=False, places=places, say=said.append
    )
    for name in ("dotmac-backup-status.service", "dotmac-backup-status.timer"):
        assert any(str(places.unit.parent / name) in line for line in said)
