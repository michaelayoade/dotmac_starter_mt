"""Real containers, real users: the web service cannot read the worker's key.

Opt in with `DOTMAC_CONTAINER_PROOF=1` (needs Docker and the package index).
`dotmac-app-key create` runs as root in one container, then containers running
as the web and worker users try each file. File contents go to /dev/null.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

IMAGE = "python:3.12-slim"
KERNEL = Path(__file__).resolve().parent.parent / "packages/dotmac-kernel"
WEB = ["--user", "10001:2001"]
WORKER = ["--user", "10002:2002", "--group-add", "2001"]

pytestmark = pytest.mark.skipif(
    os.getenv("DOTMAC_CONTAINER_PROOF") != "1" or shutil.which("docker") is None,
    reason="run container_proof/run.sh: set DOTMAC_CONTAINER_PROOF=1",
)


def _docker(*args: str, timeout: int = 600) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed argv, test only
        ["docker", *args],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=timeout,
    )


@pytest.fixture(scope="module")
def keys() -> Iterator[str]:
    """A container holding /keys on its own anonymous volume."""
    name = f"c1-integrator-keys-{uuid.uuid4().hex[:8]}"
    started = _docker(
        "run",
        "-d",
        "--name",
        name,
        "-v",
        "/keys",
        "-v",
        f"{KERNEL}:/src:ro",
        "-e",
        "DOTMAC_APP_KEY_DIR=/keys",
        "-e",
        "DOTMAC_APP_NAME=proof",
        "-e",
        "MIGRATION_DATABASE_URL=sqlite:////tmp/app.db",
        IMAGE,
        "sleep",
        "900",
    )
    assert started.returncode == 0, started.stderr
    try:
        for command in (
            "cp -r /src /tmp/kernel && pip install -q '/tmp/kernel[settings-crypto]'",
            'python -c "from sqlalchemy import create_engine; '
            "from dotmac_kernel.app_keys import key_checks; "
            "key_checks.create(create_engine('sqlite:////tmp/app.db'))\"",
            "dotmac-app-key create --web-gid 2001 --worker-gid 2002",
        ):
            result = _docker("exec", name, "sh", "-c", command)
            assert result.returncode == 0, result.stderr[-2000:]
        yield name
    finally:
        _docker("rm", "-f", "-v", name)


def _reads(keys: str, user: list[str], path: str) -> bool:
    result = _docker(
        "run",
        "--rm",
        *user,
        "--volumes-from",
        f"{keys}:ro",
        IMAGE,
        "sh",
        "-c",
        f"cat {path} > /dev/null",
    )
    if result.returncode:
        assert "Permission denied" in result.stderr, result.stderr
    return result.returncode == 0


def _expect_rights(keys: str) -> None:
    assert _reads(keys, WEB, "/keys/web/web.keys") is True
    assert _reads(keys, WEB, "/keys/worker/worker.keys") is False
    assert _reads(keys, WEB, "/keys/main.key") is False
    assert _reads(keys, WORKER, "/keys/web/web.keys") is True
    assert _reads(keys, WORKER, "/keys/worker/worker.keys") is True
    assert _reads(keys, WORKER, "/keys/main.key") is False


def test_web_cannot_read_the_workers_key(keys: str) -> None:
    _expect_rights(keys)


def test_rotation_without_naming_groups_keeps_the_rights(keys: str) -> None:
    result = _docker("exec", keys, "dotmac-app-key", "rotate")
    assert result.returncode == 0, result.stderr
    _expect_rights(keys)
