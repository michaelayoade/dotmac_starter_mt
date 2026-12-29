"""The programs of a new server: Docker, cosign, the engine and the agent.

The first half of `app init`, run as root from the engine file itself:

    python3 engine.pyz app init --agent agent.pyz --engine engine.pyz \\
        --unit dotmac-deploy-agent.service \\
        (--signer-key cosign.pub | --identity ID --issuer URL) [--execute]

Ubuntu 24.04 only. Refuses to change a file that exists and differs, takes no
secret, and changes nothing without `--execute`. `--remove` takes out the
service and the programs and keeps the settings, the state and the packages.
Registry login and `dotmac-server enroll` stay a person's.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess  # nosec B404 -- argv lists, shell=False
import tempfile
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from ..errors import PreconditionFailed, StepFailed

COSIGN_VERSION: Final = "v2.4.1"
COSIGN_SHA: Final = {
    "x86_64": (
        "amd64",
        "8b24b946dd5809c6bd93de08033bcf6bc0ed7d336b7785787c080f574b89249b",
    ),
    "aarch64": (
        "arm64",
        "3b2e2e3854d0356c45fe6607047526ccd04742d20bd44afb5be91fa2a6e7cb4a",
    ),
}
PACKAGES: Final = (
    "docker.io",
    "docker-compose-v2",
    "nginx",
    "python3-cryptography",
    "ca-certificates",
    "curl",
)
UNIT_NAME: Final = "dotmac-deploy-agent.service"
STATUS_NAME: Final = "dotmac-backup-status"
_STATUS_SERVICE: Final = """[Unit]
Description=Dotmac: check last night's backups and say how they stand
After=docker.service

[Service]
Type=oneshot
# Credentials of the second place, where one is used.
EnvironmentFile=-/etc/dotmac-deploy/backup-status.env
Environment=DOCKER_CONFIG=/etc/dotmac-deploy/docker
ExecStart={command} app backup-status --server {server}
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
"""
_STATUS_TIMER: Final = """[Unit]
Description=Dotmac: nightly backup status

[Timer]
OnCalendar=*-*-* 05:30:00
RandomizedDelaySec=900
Persistent=true

[Install]
WantedBy=timers.target
"""
_SERVER_COMMAND: Final = (
    "import sys; sys.path.insert(0, {agent!r}); "
    "from dotmac_deploy_agent.server_cli import main; raise SystemExit(main())"
)

Run = Callable[[Sequence[str]], str]


@dataclass(frozen=True, slots=True)
class Places:
    etc: Path = Path("/etc/dotmac-deploy")
    state: Path = Path("/var/lib/dotmac-deploy")
    agent: Path = Path("/opt/dotmac-agent/launcher.pyz")
    engine: Path = Path("/opt/dotmac-deploy/engine.pyz")
    unit: Path = Path("/etc/systemd/system") / UNIT_NAME
    cosign: Path = Path("/usr/local/bin/cosign")
    commands: Path = Path("/usr/local/bin")
    release: Path = Path("/etc/os-release")


@dataclass(frozen=True, slots=True)
class Wanted:
    agent: Path
    engine: Path
    unit: Path
    signer_key: Path | None = None
    identity: str = ""
    issuer: str = ""
    cosign_options: tuple[str, ...] = ()
    ca: Path | None = None


def _run(argv: Sequence[str]) -> str:
    done = subprocess.run(  # noqa: S603  # nosec B603 -- argv, no shell
        list(argv),
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"},
    )
    if done.returncode != 0:
        raise StepFailed("init", f"{argv[0]} exited {done.returncode}")
    return done.stdout


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read(path: Path | None, what: str) -> bytes:
    if path is None or not path.is_file():
        raise PreconditionFailed(f"{what} names no file")
    return path.read_bytes()


def _known_machine(places: Places) -> tuple[str, str]:
    said = dict(
        line.split("=", 1)
        for line in places.release.read_text("utf-8").splitlines()
        if "=" in line
    )
    if (said.get("ID", "").strip('"'), said.get("VERSION_ID", "").strip('"')) != (
        "ubuntu",
        "24.04",
    ):
        raise PreconditionFailed("this knows Ubuntu 24.04 only")
    found = COSIGN_SHA.get(platform.machine())
    if found is None:
        raise PreconditionFailed("no pinned cosign for this processor")
    return found


def _wrapper(places: Places, command: str) -> bytes:
    return (
        f"#!/bin/sh\nexport DOCKER_CONFIG={places.etc}/docker\n"
        f'exec /usr/bin/python3 -I {command} "$@"\n'
    ).encode()


def _server_toml(places: Places, wanted: Wanted) -> bytes:
    text = [
        f"state_dir = {json.dumps(str(places.state))}",
        'docker = "/usr/bin/docker"',
        "",
        "[signer]",
        f"cosign = [{json.dumps(str(places.cosign))}]",
    ]
    if wanted.signer_key:
        text.append(f"key = {json.dumps(str(places.etc / 'cosign.pub'))}")
    else:
        text += [
            f"identity = {json.dumps(wanted.identity)}",
            f"issuer = {json.dumps(wanted.issuer)}",
        ]
    if wanted.cosign_options:
        text.append(f"options = {json.dumps(list(wanted.cosign_options))}")
    text += [
        "",
        "[environments]",
        "",
        "[agent]",
        f"engine = [{json.dumps(str(places.commands / 'dotmac-deploy'))}]",
    ]
    if wanted.ca:
        text.append(f"ca_file = {json.dumps(str(places.etc / 'ca.pem'))}")
    return ("\n".join(text) + "\n").encode()


def _files(places: Places, wanted: Wanted) -> list[tuple[Path, bytes, int]]:
    if wanted.signer_key:
        if wanted.identity or wanted.issuer:
            raise PreconditionFailed("give a signer key or an identity, not both")
    elif not (wanted.identity and wanted.issuer):
        raise PreconditionFailed(
            "name the signer: --signer-key, or --identity and --issuer"
        )
    server_command = _SERVER_COMMAND.format(agent=str(places.agent))
    found = [
        (places.agent, _read(wanted.agent, "--agent"), 0o644),
        (places.engine, _read(wanted.engine, "--engine"), 0o644),
        (places.unit, _read(wanted.unit, "--unit"), 0o644),
        (
            places.commands / "dotmac-deploy",
            _wrapper(places, str(places.engine)),
            0o755,
        ),
        (
            places.commands / "dotmac-server",
            _wrapper(places, f'-c "{server_command}"'),
            0o755,
        ),
        (
            places.unit.parent / f"{STATUS_NAME}.service",
            _STATUS_SERVICE.format(
                command=places.commands / "dotmac-deploy",
                server=places.etc / "server.toml",
            ).encode(),
            0o644,
        ),
        (places.unit.parent / f"{STATUS_NAME}.timer", _STATUS_TIMER.encode(), 0o644),
    ]
    for path, what, name in (
        (wanted.signer_key, "--signer-key", "cosign.pub"),
        (wanted.ca, "--ca", "ca.pem"),
    ):
        if path:
            data = _read(path, what)
            if b"PRIVATE" in data:
                raise PreconditionFailed(f"{what} holds a private key")
            found.append((places.etc / name, data, 0o644))
    return found


def _write(path: Path, data: bytes, mode: int) -> None:
    part = path.with_name(f"{path.name}.part")
    part.unlink(missing_ok=True)
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "wb") as handle:
        os.fchmod(handle.fileno(), mode)
        handle.write(data)
    os.replace(part, path)


def _signer_differs(path: Path, wanted: bytes) -> bool:
    """Only the signer is this command's business once the file exists."""
    try:
        have = tomllib.loads(path.read_text("utf-8")).get("signer")
    except (OSError, tomllib.TOMLDecodeError):
        return True
    return have != tomllib.loads(wanted.decode())["signer"]


def install(
    wanted: Wanted,
    *,
    execute: bool,
    places: Places | None = None,
    run: Run = _run,
    say: Callable[[str], None] = print,
) -> None:
    places = places or Places()
    arch, cosign_sha = _known_machine(places)
    if execute and os.geteuid() != 0:
        raise PreconditionFailed("run as root")
    files = _files(places, wanted)
    server = places.etc / "server.toml"
    server_text = _server_toml(places, wanted)
    # Everything is compared before anything is changed.
    differs = [str(p) for p, data, _ in files if p.exists() and p.read_bytes() != data]
    if places.cosign.exists() and _sha(places.cosign.read_bytes()) != cosign_sha:
        differs.append(str(places.cosign))
    if server.exists() and _signer_differs(server, server_text):
        differs.append(f"{server} (signer, or unreadable)")
    if differs:
        raise PreconditionFailed(
            f"differs from what would be installed, nothing changed: {differs}"
        )
    say(f"packages: {' '.join(PACKAGES)}")
    say(f"cosign {COSIGN_VERSION} sha256:{cosign_sha}")
    for path, data, _ in files:
        say(f"{path} sha256:{_sha(data)}")
    if wanted.identity:
        say(f"signer {wanted.identity} ({wanted.issuer})")
    if not execute:
        say("DRY RUN. Nothing was changed. Re-run with --execute.")
        return
    # Only what is missing: running this again never upgrades by surprise.
    missing = []
    for package in PACKAGES:
        try:
            state = run(["dpkg-query", "-W", "-f=${db:Status-Status}", package])
        except StepFailed:
            state = ""
        if state != "installed":
            missing.append(package)
    if missing:
        run(["apt-get", "update", "-q"])
        run(["apt-get", "install", "-q", "-y", "--no-install-recommends", *missing])
    run(["systemctl", "enable", "--now", "docker.service"])
    if not places.cosign.exists():
        url = (
            "https://github.com/sigstore/cosign/releases/download/"
            f"{COSIGN_VERSION}/cosign-linux-{arch}"
        )
        with tempfile.TemporaryDirectory() as work:
            got = Path(work) / "cosign"
            run(
                ["curl", "-fsSL", "--proto", "=https", "--tlsv1.2", "-o", str(got), url]
            )
            data = got.read_bytes()
        if _sha(data) != cosign_sha:
            raise PreconditionFailed("cosign download differs from its pin")
        _write(places.cosign, data, 0o755)
    releases = places.state / "agent" / "releases"
    for folder, mode in (
        (places.agent.parent, 0o755),
        (places.engine.parent, 0o755),
        (places.etc, 0o755),
        (places.state, 0o700),
        (places.state / "agent", 0o700),
        (releases, 0o700),
        (places.etc / "docker", 0o700),
    ):
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(mode)
    for path, data, mode in files:
        _write(path, data, mode)
    if not server.exists():
        _write(server, server_text, 0o600)
    # Updates own the releases once the first one is there.
    current = releases / "current"
    if not current.is_symlink():
        agent = next(data for path, data, _ in files if path == places.agent)
        name = f"installed-{_sha(agent)[:12]}.pyz"
        _write(releases / name, agent, 0o600)
        current.symlink_to(name)
    run(["systemctl", "daemon-reload"])
    run(["systemctl", "enable", "--now", UNIT_NAME])
    run(["systemctl", "enable", "--now", f"{STATUS_NAME}.timer"])
    say("installed. Next, as root on this server:")
    say(f"  docker --config {places.etc}/docker login <registry>   (if it asks)")
    say("  dotmac-server enroll <url> <code> --key sha256:<fingerprint> --execute")
    say("  dotmac-server allow <environment> <folder> --execute")


def remove(
    *,
    execute: bool,
    places: Places | None = None,
    run: Run = _run,
    say: Callable[[str], None] = print,
) -> None:
    places = places or Places()
    programs = (
        places.unit,
        places.agent,
        places.engine,
        places.commands / "dotmac-deploy",
        places.commands / "dotmac-server",
        places.unit.parent / f"{STATUS_NAME}.service",
        places.unit.parent / f"{STATUS_NAME}.timer",
    )
    if not execute:
        say(f"DRY RUN. Would stop the agent and remove {[str(p) for p in programs]}.")
        return
    if os.geteuid() != 0:
        raise PreconditionFailed("run as root")
    if places.unit.exists():
        run(["systemctl", "disable", "--now", UNIT_NAME])
    if (places.unit.parent / f"{STATUS_NAME}.timer").exists():
        run(["systemctl", "disable", "--now", f"{STATUS_NAME}.timer"])
    for path in programs:
        path.unlink(missing_ok=True)
    run(["systemctl", "daemon-reload"])
    say(f"removed; {places.etc}, {places.state} and the packages are kept")
