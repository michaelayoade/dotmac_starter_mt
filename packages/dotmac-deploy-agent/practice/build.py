# script-kind: developer-check
# ruff: noqa: S603, S607 -- practice tools: fixed programs, no shell
"""Everything the practice server needs from the Mac, made in a state folder
outside the repository: practice keys, the registry, the two programs and the
signed sample images. Safe to run again. All keys and data here are invented.

    python build.py --engine <checkout with the deploy engine> [--state DIR]
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import zipapp
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID

PACKAGE = Path(__file__).resolve().parents[1]
REGISTRY_NAME = "dotmac-practice-registry"
LABEL = "dotmac.practice"
PORT = 5055
USER = "practice"
COSIGN = "ghcr.io/sigstore/cosign/cosign:v2.4.1"
VERSIONS = ("v1", "v2", "v3")


def _host() -> str:
    """The daemon the person's own context names; `--config` would lose it."""
    if "DOCKER_HOST" not in os.environ:
        done = subprocess.run(
            ["docker", "context", "inspect", "-f", "{{.Endpoints.docker.Host}}"],
            capture_output=True,
            text=True,
            check=True,
        )
        os.environ["DOCKER_HOST"] = done.stdout.strip()
    return os.environ["DOCKER_HOST"]


def docker(state: Path, *args: str, stdin: str | None = None) -> str:
    done = subprocess.run(
        ["docker", "--config", str(state / "docker"), *args],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=900,
        env={**os.environ, "DOCKER_HOST": _host()},
    )
    if done.returncode != 0:
        raise SystemExit(f"docker {args[0]} failed: {done.stderr[-1500:]}")
    return done.stdout.strip()


def private(path: Path, data: bytes) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)


def _certificate(subject: str, key, issuer: str, signer, *, ca: bool):
    now = datetime.now(UTC)
    name = lambda cn: x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])  # noqa: E731
    built = (
        x509.CertificateBuilder()
        .subject_name(name(subject))
        .issuer_name(name(issuer))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=90))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()),
            False,
        )
    )
    if ca:
        built = built.add_extension(
            x509.KeyUsage(True, False, False, False, False, True, True, False, False),
            critical=True,
        )
    else:
        built = built.add_extension(
            x509.SubjectAlternativeName([x509.DNSName("localhost")]), False
        )
    return built.sign(signer, hashes.SHA256())


def keys(state: Path) -> None:
    pem = serialization.Encoding.PEM
    if not (state / "cp.pem").exists():
        ca_key = ec.generate_private_key(ec.SECP256R1())
        cp_key = ec.generate_private_key(ec.SECP256R1())
        ca = _certificate("practice CA", ca_key, "practice CA", ca_key, ca=True)
        leaf = _certificate("localhost", cp_key, "practice CA", ca_key, ca=False)
        (state / "ca.pem").write_bytes(ca.public_bytes(pem))
        (state / "cp.pem").write_bytes(leaf.public_bytes(pem))
        private(
            state / "cp.key",
            cp_key.private_bytes(
                pem,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            ),
        )
    if not (state / "order.key").exists():
        private(
            state / "order.key",
            Ed25519PrivateKey.generate().private_bytes(
                serialization.Encoding.Raw,
                serialization.PrivateFormat.Raw,
                serialization.NoEncryption(),
            ),
        )


def registry(state: Path) -> None:
    password = state / "registry-password"
    if not password.exists():
        private(password, secrets.token_urlsafe(24).encode())
    word = password.read_text()
    htpasswd = state / "registry-auth" / "htpasswd"
    if not htpasswd.exists():
        done = subprocess.run(
            ["htpasswd", "-niB", USER], input=word, capture_output=True, text=True
        )
        private(htpasswd, done.stdout.encode())
    auth = base64.b64encode(f"{USER}:{word}".encode()).decode()
    private(
        state / "docker" / "config.json",
        json.dumps({"auths": {f"localhost:{PORT}": {"auth": auth}}}).encode(),
    )
    found = docker(state, "ps", "-a", "-q", "--filter", f"name=^{REGISTRY_NAME}$")
    if found:
        mine = docker(state, "ps", "-a", "-q", "--filter", f"label={LABEL}=registry")
        if found not in mine.split():
            raise SystemExit("a container of that name is not this practice's")
        docker(state, "start", REGISTRY_NAME)
        return
    docker(
        state,
        "run",
        "-d",
        "--name",
        REGISTRY_NAME,
        "--label",
        f"{LABEL}=registry",
        "--restart",
        "unless-stopped",
        "-p",
        f"127.0.0.1:{PORT}:{PORT}",
        "-e",
        f"REGISTRY_HTTP_ADDR=0.0.0.0:{PORT}",
        "-e",
        "REGISTRY_AUTH=htpasswd",
        "-e",
        "REGISTRY_AUTH_HTPASSWD_REALM=practice",
        "-e",
        "REGISTRY_AUTH_HTPASSWD_PATH=/auth/htpasswd",
        "-v",
        f"{state / 'registry-auth'}:/auth:ro",
        "registry:2",
    )


def cosign(state: Path, *args: str) -> str:
    return docker(
        state,
        "run",
        "--rm",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "--network",
        f"container:{REGISTRY_NAME}",
        "-v",
        f"{state / 'cosign'}:/keys",
        "-v",
        f"{state / 'docker'}:/docker:ro",
        "-w",
        "/keys",
        "-e",
        "DOCKER_CONFIG=/docker",
        "-e",
        "HOME=/tmp",
        "-e",
        "COSIGN_PASSWORD=",
        COSIGN,
        *args,
    )


def programs(state: Path, engine: Path) -> None:
    out = state / "artifacts"
    out.mkdir(mode=0o700, exist_ok=True)
    wanted = {
        "agent.pyz": (PACKAGE / "src", "dotmac_deploy_agent.cli:main"),
        "engine.pyz": (
            engine / "packages/dotmac-deployment-foundation/src",
            "dotmac_deployment_foundation.cli:main",
        ),
    }
    for name, (source, entry) in wanted.items():
        with tempfile.TemporaryDirectory() as scratch:
            tree = Path(scratch) / "src"
            shutil.copytree(source, tree, ignore=shutil.ignore_patterns("__pycache__"))
            zipapp.create_archive(tree, out / name, main=entry)
    # A newer agent, for the self-update: the same code with a later number.
    with tempfile.TemporaryDirectory() as scratch:
        tree = Path(scratch) / "src"
        shutil.copytree(
            PACKAGE / "src", tree, ignore=shutil.ignore_patterns("__pycache__")
        )
        init = tree / "dotmac_deploy_agent" / "__init__.py"
        text = init.read_text()
        assert "BUILD = 1" in text and "0.1.0a1" in text
        init.write_text(
            text.replace("BUILD = 1", "BUILD = 2").replace("0.1.0a1", "0.1.0a2")
        )
        zipapp.create_archive(
            tree, out / "agent-next.pyz", main="dotmac_deploy_agent.cli:main"
        )


def _push(state: Path, reference: str) -> str:
    """Pinned by the digest the registry took, which for a multi-platform base
    image is not the one the local store remembers."""
    said = docker(state, "push", reference)
    digest = re.findall(r"digest: (sha256:[0-9a-f]{64})", said)[-1]
    return f"{reference.rsplit(':', 1)[0]}@{digest}"


def _sign(state: Path, pinned: str, commit: str) -> None:
    cosign(
        state,
        "sign",
        "--key",
        "/keys/cosign.key",
        "-a",
        f"commit={commit}",
        "--tlog-upload=false",
        "--allow-insecure-registry",
        "--yes",
        pinned,
    )


def images(state: Path, engine: Path) -> None:
    (state / "cosign").mkdir(mode=0o700, exist_ok=True)
    if not (state / "cosign" / "cosign.pub").exists():
        cosign(state, "generate-key-pair")
    fixture = state / "fixture"
    shutil.rmtree(fixture, ignore_errors=True)
    shutil.copytree(engine / "tests/fixtures/deploy_engine_app", fixture)
    # A real app's containers come back after a restart of the machine.
    for compose in fixture.glob("deploy/*/compose.yml"):
        text = compose.read_text()
        compose.write_text(
            text.replace("    env_file:", "    restart: unless-stopped\n    env_file:")
        )
    made: dict[str, dict[str, str]] = {}
    builds = [(v, v, str(int(v[1:])) * 40, True) for v in VERSIONS]
    builds.append(("unsigned", "v2", "2" * 40, False))
    for tag, version, commit, signed in builds:
        reference = f"localhost:{PORT}/demo:{tag}"
        docker(
            state,
            "build",
            "-q",
            "-t",
            reference,
            "--label",
            f"{LABEL}={tag}",
            "--build-arg",
            f"VERSION={version}",
            "--build-arg",
            f"REVISION={commit}",
            str(fixture),
        )
        pinned = _push(state, reference)
        if signed:
            _sign(state, pinned, commit)
        made[tag] = {"image": pinned, "commit": commit}
    with tempfile.TemporaryDirectory() as scratch:
        shutil.copy(state / "artifacts" / "agent-next.pyz", f"{scratch}/agent.pyz")
        Path(scratch, "Dockerfile").write_text(
            "FROM scratch\nCOPY agent.pyz /dotmac/agent/agent.pyz\n"
        )
        reference = f"localhost:{PORT}/agent:2"
        commit = "a" * 40
        docker(
            state,
            "build",
            "-q",
            "-t",
            reference,
            "--label",
            f"org.opencontainers.image.revision={commit}",
            "--label",
            "io.dotmac.agent.build=2",
            scratch,
        )
        pinned = _push(state, reference)
        _sign(state, pinned, commit)
        made["agent"] = {"image": pinned, "commit": commit}
    # The database the sample app uses; the practice server has no internet.
    reference = f"localhost:{PORT}/postgres:16-alpine"
    docker(state, "tag", "postgres:16-alpine", reference)
    made["postgres"] = {"image": _push(state, reference), "commit": ""}
    (state / "images.json").write_text(json.dumps(made, indent=1))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--state", type=Path, default=Path.home() / ".dotmac-practice")
    args = parser.parse_args()
    state = args.state.resolve()
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    keys(state)
    registry(state)
    programs(state, args.engine.resolve())
    images(state, args.engine.resolve())
    print(f"practice files are in {state}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
