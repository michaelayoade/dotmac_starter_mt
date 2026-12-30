# ruff: noqa: S603
"""The database container's image, however the container was told to run it.

Containers and the built image are this test's own and removed by name.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from dotmac_deployment_foundation import dataset_backup
from dotmac_deployment_foundation.spec import BackupServer

DOCKER = shutil.which("docker") or ""
POSTGRES = "postgres:16-alpine"
REQUIRED = os.environ.get("DOTMAC_REQUIRE_DOCKER") == "1"
pytestmark = [pytest.mark.slow]


def _docker(*args: str, stdin: str | None = None, check: bool = True) -> str:
    done = subprocess.run(
        [DOCKER, *args], input=stdin, capture_output=True, text=True, timeout=600
    )
    assert not check or done.returncode == 0, done.stderr[-2000:]
    return done.stdout.strip()


@pytest.fixture
def name() -> Iterator[str]:
    if not DOCKER or not _docker("image", "ls", "-q", POSTGRES, check=False):
        if REQUIRED:
            pytest.fail("Docker or the postgres image is not there")
        pytest.skip("run docker_images/run.sh: needs Docker with the postgres image")
    made = f"s1d-img-{uuid.uuid4().hex[:8]}"
    try:
        yield made
    finally:
        _docker("rm", "-f", "-v", made, check=False)


@pytest.mark.parametrize("how", ["tag", "digest", "both", "untagged"])
def test_the_image_is_found_however_the_container_names_it(
    name: str, how: str, tmp_path: Path
) -> None:
    found = json.loads(_docker("image", "inspect", POSTGRES))[0]
    digest = next(d for d in found["RepoDigests"] if d.startswith("postgres@"))
    built = ""
    if how == "untagged":
        built = _docker(
            "build", "-q", "-", stdin=f"FROM {POSTGRES}\nLABEL dotmac.s1={name}\n"
        )
    given = {
        "tag": POSTGRES,
        "digest": digest,
        "both": f"{POSTGRES}@{digest.split('@')[1]}",
        "untagged": built,
    }[how]
    try:
        _docker("run", "-d", "--name", name, "--entrypoint", "sleep", given, "300")
        with (tmp_path / "log").open("wb") as log:
            image = dataset_backup._image(
                dataset_backup.Docker(DOCKER),
                BackupServer(name, "demo", "postgres"),
                log,
            )
        assert image["reference"] == given
        assert image["id"] == (built or found["Id"])
    finally:
        _docker("rm", "-f", "-v", name, check=False)
        if built:
            _docker("image", "rm", built, check=False)
