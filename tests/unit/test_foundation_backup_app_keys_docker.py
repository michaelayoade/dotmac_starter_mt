"""App keys and the shared backup: what the manifest records, what a restore
pauses, and that a key never travels with a backup."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from dotmac_deployment_foundation.dataset_backup import Docker, run_backup
from dotmac_deployment_foundation.dataset_rehearsal import restore
from dotmac_deployment_foundation.errors import PreconditionFailed, StepFailed

from tests.unit.foundation_backup_orders import Signing
from tests.unit.test_foundation_backup_rehearsal_docker import _dataset
from tests.unit.test_foundation_dataset_backup_docker import (
    DOCKER,
    IMAGE,
    _docker,
    _psql,
    _start,
    pytestmark,
)

__all__ = ["pytestmark"]

# Stands in for the app's command: it leaves a mark in the database it was given.
_COMMAND = """#!/bin/sh
[ "$1" = pause ] || exit 2
exec psql "postgresql://${MIGRATION_DATABASE_URL#*://}" -v ON_ERROR_STOP=1 \\
  -c 'CREATE TABLE public.paused_by_restore (x int)'
"""


@pytest.fixture
def servers() -> Iterator[tuple[str, str]]:
    names = tuple(f"dmbk-test-keys-{uuid.uuid4().hex[:8]}" for _ in range(2))
    try:
        for name in names:
            _start(name)
        _psql(
            names[0],
            "CREATE DATABASE shop;\n\\c shop\n"
            "CREATE TABLE public.people (id int);\n"
            "INSERT INTO public.people VALUES (1);\n",
        )
        yield names[0], names[1]
    finally:
        for name in names:
            _docker("rm", "-f", "-v", name)


@pytest.fixture
def app_image(tmp_path: Path) -> Iterator[str]:
    name = f"dmbk-test-app-{uuid.uuid4().hex[:8]}"
    script = tmp_path / "dotmac-app-key"
    script.write_text(_COMMAND)
    script.chmod(0o755)
    try:
        _docker("create", "--pull", "never", "--name", name, IMAGE)
        _docker("cp", str(script), f"{name}:/usr/local/bin/dotmac-app-key")
        _docker("commit", name, f"{name}:local")
        yield f"{name}:local"
    finally:
        _docker("rm", "-f", "-v", name)
        _docker("rmi", f"{name}:local")


def _take(tmp_path: Path, container: str):  # type: ignore[no-untyped-def]
    dataset = _dataset(tmp_path, container)
    run = run_backup(
        product="shop",
        environment="test",
        dataset=dataset,
        server=dataset.server,
        docker=Docker(DOCKER),
        root=tmp_path / "runs",
        reserve_bytes=1024 * 1024,
    )
    return dataset, run


def _restore(tmp_path: Path, container: str, signing: Signing, **options):  # type: ignore[no-untyped-def]
    dataset = _dataset(tmp_path, container)
    order = signing.restore_order(
        [dataset],
        product="shop",
        environment="test",
        root=tmp_path / "runs",
        docker=Docker(DOCKER),
    )
    return restore(
        order=order,
        product="shop",
        environment="test",
        datasets=[dataset],
        docker=Docker(DOCKER),
        secrets_dir=tmp_path / "secrets",
        root=tmp_path / "runs",
        **options,
    )


def _paused(container: str) -> bool:
    said = _docker(
        "exec", container, "psql", "-U", "postgres", "-d", "shop", "-At",
        "-c", "SELECT to_regclass('public.paused_by_restore') IS NOT NULL",
    )  # fmt: skip
    return said.stdout.strip() == "t"


def test_a_restore_without_app_keys_says_the_pause_was_skipped(
    tmp_path: Path, servers: tuple[str, str], signing: Signing
) -> None:
    _, run = _take(tmp_path, servers[0])
    assert run.manifest["app_key_ids"] == []

    done, _ = _restore(tmp_path, servers[1], signing)

    assert done.paused == {"primary": False}


def test_a_restore_with_app_keys_pauses_outside_work_first(
    tmp_path: Path, servers: tuple[str, str], signing: Signing, app_image: str
) -> None:
    _psql(
        servers[0],
        "\\c shop\nCREATE TABLE public.app_key_checks (key_id text PRIMARY KEY);\n"
        "INSERT INTO public.app_key_checks VALUES ('ak-2'), ('ak-1');\n",
    )
    _, run = _take(tmp_path, servers[0])
    assert run.manifest["app_key_ids"] == ["ak-1", "ak-2"]

    with pytest.raises(PreconditionFailed, match="--app-image"):
        _restore(tmp_path, servers[1], signing)
    with pytest.raises(StepFailed, match="could not be paused"):
        _restore(tmp_path, servers[1], signing, app_image=IMAGE, data_only=True)
    assert not (tmp_path / "secrets").exists() or not any(
        (tmp_path / "secrets").iterdir()
    )
    _docker("rm", "-f", "-v", servers[1])
    _start(servers[1])

    done, _ = _restore(
        tmp_path, servers[1], signing, app_image=app_image, data_only=True
    )

    assert done.paused == {"primary": True} and _paused(servers[1])


@pytest.mark.parametrize("where", ["root-inside-keys", "keys-inside-root", "file"])
def test_a_backup_never_includes_an_app_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    root = tmp_path / "runs"
    if where == "root-inside-keys":
        monkeypatch.setenv("DOTMAC_APP_KEY_DIR", str(tmp_path))
    elif where == "keys-inside-root":
        monkeypatch.setenv("DOTMAC_APP_KEY_DIR", str(root / "keys"))
    else:
        root.mkdir(mode=0o700)
        (root / ".dmbackup-root").touch()
        (root / "main.key").write_text("not a real key")

    with pytest.raises(PreconditionFailed, match="app key"):
        _take(tmp_path, "dmbk-test-absent")

    assert not list(tmp_path.rglob("*.dmbackup.json"))
