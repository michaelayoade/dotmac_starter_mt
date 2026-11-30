"""AB5-F real-Docker end to end: a derived v3 Compose asset runs on a real daemon.

Design 7d29690f section 5. Builds a v3 descriptor with `compose_asset = "derived"`
(a loopback front network, an internal db-side network and a profile-gated migrate
placement) over busybox, then drives the REAL `ComposeHostEffects` with no retained
file anywhere: one candidate `migrate` runs from the private in-memory copy before
any host Compose file exists, `switch(image=spec.image)` installs the render, and the
daemon is asked what actually came up.

Required, not optional, in the `foundation-operator-job-docker` CI job:
`DOTMAC_REQUIRE_DOCKER=1` turns "no daemon" and "cannot pull" into failures, and the
job's junit check turns any skip into a failure.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from dotmac_deployment_foundation.providers.compose_host import ComposeHostEffects
from dotmac_deployment_foundation.render.compose import render_compose
from dotmac_deployment_foundation.spec import ProductDeploymentSpec

BASE_IMAGE = "busybox:1.36"
REQUIRED = os.environ.get("DOTMAC_REQUIRE_DOCKER") == "1"
DOCKER = shutil.which("docker")

DESCRIPTOR = """
schema = "ProductDeploymentSpec.v3"
product = "{product}"
environment = "fixture"

[assembly]
manifest_path = "deploy/product-manifest.json"
manifest_digest = "sha256:{manifest}"

[image]
reference = "{image}"
source_revision = "{revision}"

[runtime_materials]
names = ["DATABASE_URL", "MIGRATION_DATABASE_URL", "BACKUP_DATABASE_URL"]

[[roles]]
code = "app"
command = ["sleep", "300"]
materials = ["DATABASE_URL"]
[roles.resources]
cpus = "0.5"
memory = "64m"
[roles.health.live]
path = "/health"
port = 8000

[migration]
command = ["true"]
heads_command = ["true"]
owner_material = "MIGRATION_DATABASE_URL"
expected_heads = ["head_one"]
compatibility = "maintenance_required"

[backup]
[[backup.datasets]]
code = "primary"
kind = "postgres"
material = "BACKUP_DATABASE_URL"
retention_days = 14

[compose_topology]
compose_asset = "derived"
roles_depend_on_migrate = false

[[compose_topology.networks]]
code = "front"
loopback_default = true

[[compose_topology.networks]]
code = "db"
internal = true

[[compose_topology.placements]]
code = "migrate"
networks = ["db"]
profiles = ["ops"]

[[compose_topology.placements]]
code = "app"
networks = ["front", "db"]
"""


def _ok(*args: str, timeout: int = 180) -> subprocess.CompletedProcess[str]:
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


def _containers(product: str, *, running_only: bool = False) -> list[str]:
    args = ["ps", "-q" if running_only else "-aq"]
    args += ["--filter", f"label=io.dotmac.deployment.product={product}"]
    return _ok(*args).stdout.split()


def test_derived_compose_asset_runs_on_a_real_daemon(tmp_path: Path) -> None:
    if REQUIRED:
        assert _docker_usable(), "DOTMAC_REQUIRE_DOCKER=1 but no usable Docker"
    pulled = _ok("pull", BASE_IMAGE, timeout=300)
    if pulled.returncode != 0:
        assert not REQUIRED, f"cannot pull {BASE_IMAGE}"
        pytest.skip(f"cannot pull {BASE_IMAGE}")
    repo_digest = _ok(
        "image", "inspect", "--format", "{{index .RepoDigests 0}}", BASE_IMAGE
    ).stdout.strip()
    assert "@sha256:" in repo_digest, f"no RepoDigest for {BASE_IMAGE}"

    product = "fdnderived" + uuid.uuid4().hex[:8]
    spec = ProductDeploymentSpec.loads(
        DESCRIPTOR.format(
            product=product,
            image=repo_digest,
            manifest="c" * 64,
            revision="d" * 40,
        ),
        source="<ab5f>",
    )
    assert spec.compose_topology is not None
    assert spec.compose_topology.compose_asset == "derived"
    (tmp_path / ".env").write_text(
        "DATABASE_URL=fixture-db\n"
        "MIGRATION_DATABASE_URL=fixture-owner\n"
        "BACKUP_DATABASE_URL=fixture-backup\n",
        encoding="utf-8",
    )
    # No retained asset is supplied and no host Compose file exists yet.
    effects = ComposeHostEffects(spec, tmp_path)
    target = tmp_path / "docker-compose.yml"
    assert not target.exists()
    rendered = render_compose(spec)
    base = effects._compose_argv
    try:
        # One candidate migrate runs from the private in-memory copy, with no
        # host Compose file on disk at all.
        result = effects.run_migration_command(
            ["true"],
            timeout_seconds=170,
            materials=["MIGRATION_DATABASE_URL"],
            image=spec.image,
        )
        assert result.ok, f"candidate migrate failed: {result.stderr[-300:]}"
        assert not target.exists(), "a candidate operation wrote the host file"
        assert not list(tmp_path.glob(".foundation-candidate-*"))

        effects.switch(timeout_seconds=170, image=spec.image)

        assert target.read_bytes() == rendered.encode("utf-8")
        assert (target.stat().st_mode & 0o777) == 0o600
        config = subprocess.run(  # noqa: S603  # nosec B603
            [*base, "config", "-q"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert config.returncode == 0, f"compose config -q: {config.stderr[-300:]}"

        running = _containers(product, running_only=True)
        assert len(running) == 1, "the app role must be running"
        labels = _ok("inspect", "--format", "{{json .Config.Labels}}", running[0])
        assert "io.dotmac.deployment.service.name" in labels.stdout
        assert f'"io.dotmac.deployment.product":"{product}"' in labels.stdout
        internal = _ok(
            "network", "inspect", "--format", "{{.Internal}}", f"{product}_db"
        )
        assert internal.stdout.strip() == "true", internal.stderr
        front = _ok(
            "network", "inspect", "--format", "{{.Internal}}", f"{product}_front"
        )
        assert front.stdout.strip() == "false", front.stderr
    finally:
        subprocess.run(  # noqa: S603  # nosec B603
            [*base, "down", "-v", "--remove-orphans", "-t", "1"],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
            env={
                **os.environ,
                "DATABASE_URL": "x",
                "MIGRATION_DATABASE_URL": "x",
                "BACKUP_DATABASE_URL": "x",
            },
        )
    assert _containers(product) == [], "containers survived the teardown"
