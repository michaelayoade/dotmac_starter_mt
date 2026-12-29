# ruff: noqa: F811 -- pytest fixtures imported by name
"""Refusals and faults: bad images, full disk, two orders, a bad backup."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from dotmac_deployment_foundation.errors import (
    LockUnavailableError,
    PreconditionFailed,
    StepFailed,
)

from tests.unit.deploy_engine_support import REVISION, App, docker
from tests.unit.test_deploy_engine_docker import OLD, app, lab  # noqa: F401

pytestmark = [pytest.mark.slow]


def _untouched(app: App) -> None:
    assert (app.served(), app.heads()) == ("v1", "r1")
    assert app.running_versions() == OLD
    assert not app.leftovers()


@pytest.mark.parametrize(
    "image,code",
    [("unsigned", "signature"), ("mislabelled", "label"), ("tag", "not_a_digest")],
)
def test_an_image_that_is_not_ours_is_refused(app: App, image: str, code: str) -> None:
    reference = (
        app.lab.images["v2"].split("@")[0] + ":v2"
        if image == "tag"
        else app.lab.images[image]
    )
    # The lab built it here; a server has never seen it.
    if image == "unsigned":
        docker("image", "rm", "-f", f"{reference.split('@')[0]}:unsigned", reference)
    with pytest.raises(PreconditionFailed) as refused:
        app.engine().prepare(reference, REVISION["v2"])
    assert refused.value.code == code
    if image == "unsigned":
        assert app.engine().host.image(reference) is None, "never pulled"
    _untouched(app)


def test_orders_that_are_refused(app: App) -> None:
    with pytest.raises(PreconditionFailed, match="not prepared"):
        app.engine().deploy(*app.image("v2"))
    app.engine().prepare(*app.image("v2"))
    later = app.engine(clock=lambda: time.time() + 25 * 3600)
    with pytest.raises(PreconditionFailed, match="too old"):
        later.deploy(*app.image("v2"))
    app.values.write_text("BREAK=none\n")
    with pytest.raises(PreconditionFailed, match="missing on this server"):
        app.engine().deploy(*app.image("v2"))
    app.write_values("none")
    assert app.engine().deploy(*app.image("v2"))["result"] == "succeeded"
    with pytest.raises(PreconditionFailed, match="go-back"):
        app.engine().prepare(*app.image("v1"))


def test_a_version_that_fails_the_trial_is_not_prepared(app: App) -> None:
    app.write_values("ready")
    with pytest.raises(StepFailed, match="did not become ready"):
        app.engine().prepare(*app.image("v3"))
    assert app.engine().status()["prepared"] is None
    app.write_values("none")
    _untouched(app)


def test_too_little_space_is_refused_with_the_amount(app: App) -> None:
    text = (app.folder / "environment.toml").read_text()
    (app.folder / "environment.toml").write_text(
        text.replace("reserve_bytes = 1048576", "reserve_bytes = 1000000000000000")
    )
    with pytest.raises(PreconditionFailed, match=r"\d+ bytes are needed"):
        app.engine().prepare(*app.image("v2"))
    _untouched(app)


@pytest.fixture
def small_disk(tmp_path: Path) -> Iterator[Path]:
    """A real 40 MB volume, so that a full disk is a real ENOSPC."""
    tool = shutil.which("hdiutil")
    if not tool:
        pytest.skip("needs hdiutil to make a small volume")
    image, mount = tmp_path / "small.dmg", tmp_path / "small"
    mount.mkdir()
    for command in (
        [tool, "create", "-size", "40m", "-fs", "HFS+", "-volname", "s1d", str(image)],
        [tool, "attach", str(image), "-nobrowse", "-mountpoint", str(mount)],
    ):
        subprocess.run(command, check=True, capture_output=True)  # noqa: S603
    try:
        yield mount.resolve()
    finally:
        subprocess.run(  # noqa: S603
            [tool, "detach", str(mount), "-force"], capture_output=True
        )


def _fill(folder: Path) -> None:
    fd = os.open(folder / "filler", os.O_WRONLY | os.O_CREAT)
    try:
        size = 1024 * 1024
        while size:
            try:
                os.write(fd, os.urandom(size))
            except OSError as error:
                assert error.errno == errno.ENOSPC
                size //= 2
    finally:
        os.close(fd)


@pytest.mark.parametrize("at", ["close:done", "migrate:done", "switch:done"])
def test_a_disk_that_fills_during_a_closed_deploy(
    app: App, small_disk: Path, at: str
) -> None:
    server = app.folder / "server.toml"
    server.write_text(
        server.read_text().replace(str(app.state), str(small_disk / "state"))
    )
    state = app.state / app.name
    moved = small_disk / "state" / app.name
    moved.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(state, moved, dirs_exist_ok=True)
    app.engine().prepare(*app.image("v3"))

    def hook(step: str, point: str) -> None:
        if f"{step}:{point}" == at:
            _fill(small_disk)

    outcome = app.did(app.engine(hook=hook).deploy(*app.image("v3")))
    (small_disk / "filler").unlink()
    if outcome["status"] == "failed":
        assert outcome["database"] == "unchanged"
        _untouched(app)
    elif outcome["status"] == "needs-choice":
        assert app.served() == "maintenance"
        assert app.engine().restore()["result"] == "succeeded"
        _untouched_but_kept(app)
    else:
        assert (outcome["status"], app.served()) == ("done", "v3")


def _untouched_but_kept(app: App) -> None:
    assert (app.served(), app.heads()) == ("v1", "r1")
    assert app.running_versions() == OLD


def test_a_backup_that_cannot_be_taken_brings_the_old_version_back(app: App) -> None:
    app.engine().prepare(*app.image("v3"))

    def hook(step: str, point: str) -> None:
        if (step, point) == ("close", "done"):
            app.lab.psql(f"ALTER DATABASE {app.db_name} SET demo.token = 'x'")

    try:
        outcome = app.did(app.engine(hook=hook).deploy(*app.image("v3")))
    finally:
        # The shared backup judges every database in the server.
        app.lab.psql(f"ALTER DATABASE {app.db_name} RESET demo.token")
    assert (outcome["status"], outcome["database"]) == ("failed", "unchanged")
    assert "custom setting" in outcome["reason"]
    _untouched(app)


def _failed_closed_deploy(app: App) -> Path:
    app.engine().prepare(*app.image("v3"))
    app.write_values("ready")
    assert app.engine().deploy(*app.image("v3"))["result"] == "needs_choice"
    app.write_values("none")
    return Path(app.engine().status()["run"]["backup"])


def _dump(manifest: Path) -> tuple[Path, dict, dict]:
    data = json.loads(manifest.read_text())
    entry = next(a for a in data["artifacts"] if a["role"] == "dump")
    return manifest.parent / entry["file"], entry, data


def test_an_unreadable_backup_is_not_restored(app: App) -> None:
    manifest = _failed_closed_deploy(app)
    dump, _, _ = _dump(manifest)
    dump.write_bytes(dump.read_bytes()[:200])
    with pytest.raises(PreconditionFailed, match="not usable"):
        app.engine().restore()
    assert app.engine().status()["run"]["status"] == "needs-choice"
    assert app.served() == "maintenance"
    assert app.databases() == [app.db_name]


def test_a_restore_that_fails_halfway_leaves_the_database_alone(app: App) -> None:
    manifest = _failed_closed_deploy(app)
    dump, entry, data = _dump(manifest)
    good, recorded = dump.read_bytes(), manifest.read_text()
    # Cut in half, with the manifest agreeing: only pg_restore can notice.
    cut = good[: len(good) - 200]
    dump.write_bytes(cut)
    entry.update(bytes=len(cut), digest=hashlib.sha256(cut).hexdigest())
    manifest.write_text(json.dumps(data))
    outcome = app.did(app.engine().restore())
    assert outcome["status"] == "needs-choice", outcome
    assert app.served() == "maintenance"
    assert app.databases() == [app.db_name]
    assert app.heads() == "r2", "the failed database is still the live one"
    dump.write_bytes(good)
    manifest.write_text(recorded)
    assert app.engine().restore()["result"] == "succeeded"
    _untouched_but_kept(app)


def test_two_orders_at_once(app: App) -> None:
    app.engine().prepare(*app.image("v2"))
    seen: list[str] = []

    def hook(step: str, point: str) -> None:
        if (step, point) == ("backup", "start"):
            with pytest.raises(LockUnavailableError, match=app.name) as refused:
                app.engine().deploy(*app.image("v2"))
            seen.append(str(refused.value))

    assert app.engine(hook=hook).deploy(*app.image("v2"))["result"] == "succeeded"
    assert seen


def test_a_broken_running_version_still_takes_its_fix(app: App) -> None:
    app.engine().prepare(*app.image("v2"))
    project = f"label=com.docker.compose.project={app.name}-web-a"
    docker("kill", *docker("ps", "-q", "--filter", project).split())
    assert app.engine().deploy(*app.image("v2"))["result"] == "succeeded"
    assert app.served() == "v2"
