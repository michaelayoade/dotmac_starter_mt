"""F2 real-daemon proof: client-mode capture of a FORCE-RLS database, with age.

A real PG16 server, an INTERNAL Docker network, a BYPASSRLS backup login, an age
identity generated per run. Capture, verify, decrypt (CI only), restore into a
scratch database, then check owner, ACL, policy and rows survived.

The `foundation-operator-job-docker` CI job sets `DOTMAC_REQUIRE_DOCKER=1`, so a
missing daemon, a failed pull or a missing `age` FAILS there instead of
skipping. Everything here is throwaway; nothing is a real credential.
"""

from __future__ import annotations

import gzip
import hashlib
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest
from dotmac_deployment_foundation.providers import compose_backup_client as client
from dotmac_deployment_foundation.providers.compose_host import (
    ComposeHostEffects,
    RetainedComposeAsset,
)
from dotmac_deployment_foundation.render.compose import render_compose
from dotmac_deployment_foundation.spec import ProductDeploymentSpec

from tests.unit import test_foundation_backup_client_capture as cap

REQUIRED = os.environ.get("DOTMAC_REQUIRE_DOCKER") == "1"
DOCKER = shutil.which("docker")
AGE = shutil.which("age")
AGE_KEYGEN = shutil.which("age-keygen")
SERVER_IMAGE = "postgres:16"


def _run(*args: str, input: str | None = None, timeout: int = 180):  # type: ignore[no-untyped-def]
    return subprocess.run(  # noqa: S603  # nosec B603
        list(args),
        input=input,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _usable() -> bool:
    if DOCKER is None or AGE is None or AGE_KEYGEN is None:
        return False
    try:
        return _run(DOCKER, "info", timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


pytestmark = pytest.mark.skipif(
    not REQUIRED and not _usable(),
    reason="needs a Docker daemon plus age and age-keygen",
)

SETUP_SQL = """
CREATE ROLE erp_owner NOLOGIN;
CREATE ROLE erp_rt NOLOGIN;
CREATE ROLE bk LOGIN PASSWORD 'bkpw' BYPASSRLS NOSUPERUSER;
CREATE DATABASE appdb OWNER erp_owner;
\\c appdb
CREATE TABLE public.leave (id int PRIMARY KEY, tenant text NOT NULL, note text);
ALTER TABLE public.leave OWNER TO erp_owner;
ALTER TABLE public.leave ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.leave FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_only ON public.leave
  USING (tenant = current_setting('app.tenant', true));
GRANT SELECT ON public.leave TO erp_rt, bk;
INSERT INTO public.leave SELECT g, 't' || (g % 3), 'row' || g
  FROM generate_series(1, 120) g;
"""


def test_client_capture_of_a_force_rls_database_restores_with_owner_and_acl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if REQUIRED:
        assert (
            _usable()
        ), "DOTMAC_REQUIRE_DOCKER=1 but docker, age or age-keygen missing"
    assert DOCKER and AGE and AGE_KEYGEN
    pulled = _run(DOCKER, "pull", SERVER_IMAGE, timeout=600)
    if pulled.returncode != 0:
        assert not REQUIRED, "cannot pull the PG16 server image"
        pytest.skip("cannot pull the PG16 server image")
    ref = _run(
        DOCKER, "image", "inspect", "--format", "{{index .RepoDigests 0}}", SERVER_IMAGE
    ).stdout.strip()
    assert "@sha256:" in ref, ref

    product = "fdnbk" + uuid.uuid4().hex[:8]
    network = f"{product}_back"
    server = f"{product}-srv"
    try:
        assert _run(DOCKER, "network", "create", "--internal", network).returncode == 0
        started = _run(
            DOCKER, "run", "-d", "--name", server, "--network", network,
            "-e", "POSTGRES_PASSWORD=superpw", ref,
        )  # fmt: skip
        assert started.returncode == 0, started.stderr
        for _ in range(60):
            if (
                _run(DOCKER, "exec", server, "pg_isready", "-U", "postgres").returncode
                == 0
            ):
                # The image restarts once after init; require two quiet seconds.
                time.sleep(2)
                if (
                    _run(
                        DOCKER, "exec", server, "pg_isready", "-U", "postgres"
                    ).returncode
                    == 0
                ):
                    break
            time.sleep(1)
        else:
            pytest.fail("PG16 never became ready")
        setup = _run(
            DOCKER, "exec", "-i", server, "psql", "-U", "postgres",
            "-v", "ON_ERROR_STOP=1", input=SETUP_SQL,
        )  # fmt: skip
        assert setup.returncode == 0, setup.stderr

        # An age identity per run. Only the public recipient reaches the host
        # file; the identity stays in this test's tmp dir.
        identity = tmp_path / "identity.txt"
        assert _run(AGE_KEYGEN, "-o", str(identity)).returncode == 0
        recipient = _run(AGE_KEYGEN, "-y", str(identity)).stdout.strip()
        recipients = tmp_path / "recipients.txt"
        recipients.write_text(recipient + "\n")
        recipients.chmod(0o644)
        monkeypatch.setattr(client, "AGE_BIN", AGE)
        monkeypatch.setattr(client, "RECIPIENTS_REQUIRED_UID", os.getuid())

        text = (
            cap.descriptor(cap._CAPTURE_AGE)
            .replace('product = "control"', f'product = "{product}"', 1)
            .replace(cap.PG_IMAGE, ref)
        )
        spec = ProductDeploymentSpec.loads(text)
        content = render_compose(spec).encode()
        asset = tmp_path / "asset.yml"
        asset.write_bytes(content)
        deploy = tmp_path / "deploy"
        deploy.mkdir()
        (deploy / ".env").write_text(
            f"BACKUP_DATABASE_URL=postgresql://bk:bkpw@{server}:5432/appdb\n"
            f"BACKUP_AGE_RECIPIENTS_FILE={recipients}\n"
        )
        effects = ComposeHostEffects(
            spec,
            deploy,
            docker_bin=DOCKER,
            backup_dir=tmp_path / "backups",
            retained_compose_assets={
                spec.image: RetainedComposeAsset(
                    asset, "sha256:" + hashlib.sha256(content).hexdigest()
                )
            },
        )
        effects.preflight_backup("primary")
        result = effects.backup("primary", timeout_seconds=300)
        assert result.path.endswith(".sql.gz.age")
        assert effects.verify_backup(result) is True
        leftovers = _run(
            DOCKER, "ps", "-aq", "--filter", "label=dotmac.foundation.backup"
        ).stdout.split()
        assert leftovers == []

        # CI-only decryption: the host never holds the identity.
        decrypted = subprocess.run(  # noqa: S603  # nosec B603
            [AGE, "-d", "-i", str(identity), result.path],
            capture_output=True,
            check=True,
        ).stdout
        sql = gzip.decompress(decrypted).decode()
        assert "OWNER TO erp_owner" in sql
        assert "GRANT SELECT ON TABLE public.leave TO erp_rt" in sql
        assert "CREATE POLICY tenant_only" in sql
        assert "FORCE ROW LEVEL SECURITY" in sql
        assert "row120" in sql  # the BYPASSRLS login saw every row

        made = _run(
            DOCKER, "exec", server, "psql", "-U", "postgres",
            "-c", "CREATE DATABASE scratch",
        )  # fmt: skip
        assert made.returncode == 0, made.stderr
        restored = _run(
            DOCKER, "exec", "-i", server, "psql", "-U", "postgres", "-d", "scratch",
            "-v", "ON_ERROR_STOP=1", input=sql,
        )  # fmt: skip
        assert restored.returncode == 0, restored.stderr
        checks = _run(
            DOCKER, "exec", server, "psql", "-U", "postgres", "-d", "scratch", "-At",
            "-c",
            "SELECT (SELECT count(*) FROM public.leave), "
            "(SELECT tableowner FROM pg_tables WHERE tablename='leave'), "
            "has_table_privilege('erp_rt','public.leave','SELECT'), "
            "(SELECT relforcerowsecurity FROM pg_class WHERE relname='leave')",
        )  # fmt: skip
        assert checks.stdout.strip() == "120|erp_owner|t|t", checks.stdout
    finally:
        _run(DOCKER, "rm", "-f", server)
        _run(DOCKER, "network", "rm", network)
