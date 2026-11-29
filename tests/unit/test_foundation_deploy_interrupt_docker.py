"""R3: the run label and the interrupt cleanup against a REAL Docker daemon.

A one-off `compose run` container (the migrate step) is launched through the
real `ComposeHostEffects`, abandoned the way a killed `docker compose` CLI
abandons it, then `stop_run_containers` must find it by its label alone, stop
and remove it, and leave the serving container of the same project untouched.

Skips cleanly when there is no usable `docker`/`docker compose`/daemon or the
tiny test image cannot be pulled (so a runner without a daemon or network does
not fail the unit job). Setup trouble skips; an assertion about the containers
fails.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest
from dotmac_deployment_foundation.providers.compose_host import ComposeHostEffects
from dotmac_deployment_foundation.spec import ProductDeploymentSpec

from tests.unit.test_deployment_foundation_compose_host import DESCRIPTOR

IMAGE = "busybox:1.36"
#: The `foundation-operator-job-docker` CI job sets this: a missing daemon, a
#: failed pull or an unavailable compose then FAILS instead of skipping.
REQUIRED = os.environ.get("DOTMAC_REQUIRE_DOCKER") == "1"
DOCKER = shutil.which("docker")


def _ok(*args: str, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603  # nosec B603
        [DOCKER or "docker", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _docker_usable() -> bool:
    if DOCKER is None:
        return False
    try:
        return (
            _ok("info", timeout=30).returncode == 0
            and _ok("compose", "version", timeout=30).returncode == 0
        )
    except (OSError, subprocess.SubprocessError):
        return False


pytestmark = pytest.mark.skipif(
    not REQUIRED and not _docker_usable(),
    reason="no usable Docker daemon / compose in this environment",
)


def test_r3_the_run_label_finds_and_removes_the_one_off_and_spares_the_service(
    tmp_path: Path,
) -> None:
    if REQUIRED:
        assert _docker_usable(), "DOTMAC_REQUIRE_DOCKER=1 but no usable Docker"
    if _ok("pull", IMAGE, timeout=300).returncode != 0:
        assert not REQUIRED, f"cannot pull {IMAGE}"
        pytest.skip(f"cannot pull {IMAGE}")
    product = "fdnint" + uuid.uuid4().hex[:8]
    spec = ProductDeploymentSpec.loads(
        DESCRIPTOR.replace('product = "example"', f'product = "{product}"'),
        source="<r3>",
    )
    compose = tmp_path / "docker-compose.yml"
    compose.write_text(
        "services:\n"
        "  serving:\n"
        "    image: ${APP_IMAGE}\n"
        '    command: ["sleep", "300"]\n'
        "  migrate:\n"
        "    image: ${APP_IMAGE}\n",
        encoding="utf-8",
    )
    env_file = tmp_path / "env"
    env_file.write_text("", encoding="utf-8")
    effects = ComposeHostEffects(
        spec,
        tmp_path,
        compose_file=compose,
        env_file=env_file,
        manage_compose_file=False,
    )
    base = effects._compose_argv
    env = {**os.environ, "APP_IMAGE": IMAGE}

    def compose_cmd(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603  # nosec B603
            [*base, *args],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
            env=env,
        )

    def labelled() -> list[str]:
        out = _ok(
            "ps", "-aq", "--filter", f"label=dotmac.deploy_run={effects._run_token}"
        )
        return out.stdout.split()

    try:
        up = compose_cmd("up", "-d", "serving")
        if up.returncode != 0:
            assert not REQUIRED, f"compose up failed: {up.stderr[-200:]}"
            pytest.skip(f"compose up unavailable here: {up.stderr[-200:]}")
        serving = compose_cmd("ps", "-q", "serving").stdout.split()
        assert len(serving) == 1
        # The migrate step: a one-off that outlives the CLI that started it.
        result = effects.run_migration_command(
            ["sleep", "300"], timeout_seconds=4, image=IMAGE
        )
        assert not result.ok, "the 4 s timeout should have ended the CLI"
        deadline = time.monotonic() + 30
        while not labelled() and time.monotonic() < deadline:
            time.sleep(0.5)
        found = labelled()
        assert len(found) == 1, "the one-off is not discoverable by its run label"
        assert (
            effects.stop_run_containers(stop_seconds=1, deadline=time.monotonic() + 100)
            == 1
        )
        assert labelled() == [], "the labelled one-off survived the cleanup"
        state = _ok("inspect", "-f", "{{.State.Running}}", serving[0])
        assert state.stdout.strip() == "true", "the serving container was touched"
        assert (
            "dotmac.deploy_run"
            not in _ok("inspect", "-f", "{{json .Config.Labels}}", serving[0]).stdout
        ), "`up` must never carry the run label"
    finally:
        compose_cmd("down", "--remove-orphans", "-t", "1")
