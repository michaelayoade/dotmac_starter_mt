"""The engine runs apart from the agent, so stopping or replacing the agent does
not cut a deploy off.

With systemd each run is a unit of its own, outside the agent's control group.
Without it, a session of its own that holds a lock while it lives. Either way the
order goes in by a private file and the answer is followed in another, so a
restarted agent finds the run again.
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
from contextlib import suppress
from pathlib import Path
from typing import Any

from .files import private_dir, write_private
from .refusal import Refusal

SYSTEMD = "systemd"
PROCESS = "process"
#: What the unit of one run gives up. It keeps the Docker socket, which is root on
#: the host, and /etc, where the proxy route and Nginx live.
PROTECTIONS = (
    "NoNewPrivileges=yes",
    "PrivateTmp=yes",
    "ProtectSystem=yes",
    "ProtectHome=read-only",
    "ProtectKernelTunables=yes",
    "ProtectKernelModules=yes",
    "ProtectKernelLogs=yes",
    "ProtectControlGroups=yes",
    "ProtectClock=yes",
    "ProtectHostname=yes",
    "RestrictNamespaces=yes",
    "RestrictRealtime=yes",
    "RestrictSUIDSGID=yes",
    "LockPersonality=yes",
    "SystemCallArchitectures=native",
    "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK",
)
#: The engine's other output is kept up to this size, and once before.
LOG_LIMIT = 10 * 1024 * 1024


def default_mode() -> str:
    return SYSTEMD if Path("/run/systemd/system").is_dir() else PROCESS


def bounded(log: Path) -> Path:
    with suppress(FileNotFoundError):
        if log.stat().st_size > LOG_LIMIT:
            os.replace(log, log.with_name(log.name + ".1"))
    return log


class Runner:
    def __init__(self, folder: Path, log: Path, mode: str) -> None:
        self.folder = private_dir(folder)
        self.log = log
        self.mode = mode
        self._children: dict[str, subprocess.Popen[bytes]] = {}

    def _path(self, name: str, suffix: str) -> Path:
        return self.folder / f"{name}.{suffix}"

    @staticmethod
    def unit(name: str) -> str:
        return f"dotmac-order-{name}.service"

    def start(self, name: str, argv: list[str], request: bytes) -> bool:
        """False when it cannot be told whether the run started."""
        given, said = self._path(name, "in"), self._path(name, "out")
        write_private(given, request)
        write_private(said, b"")
        bounded(self.log)
        if self.mode == SYSTEMD:
            return self._start_unit(name, argv, given, said)
        self._start_process(name, argv, given, said)
        return True

    def _start_unit(self, name: str, argv: list[str], given: Path, said: Path) -> bool:
        properties = (
            *PROTECTIONS,
            f"StandardInput=file:{given}",
            f"StandardOutput=append:{said}",
            f"StandardError=append:{self.log}",
        )
        command = ["systemd-run", "--quiet", "--collect", "--unit", self.unit(name)]
        # cosign keeps its trust root in the home folder, which is read-only here.
        command += ["--setenv", f"TUF_ROOT={self.folder / 'tuf'}"]
        # A unit starts with a clean environment: the registry login's folder
        # goes to the engine as the agent's own unit names it.
        if login := os.environ.get("DOCKER_CONFIG"):
            command += ["--setenv", f"DOCKER_CONFIG={login}"]
        for item in properties:
            command += ["--property", item]
        try:
            done = subprocess.run(  # noqa: S603  # nosec B603
                [*command, "--", *argv], capture_output=True, timeout=60, check=False
            )
        except subprocess.TimeoutExpired:
            return False
        except OSError:
            raise Refusal("engine_missing") from None
        return done.returncode == 0

    def _start_process(
        self, name: str, argv: list[str], given: Path, said: Path
    ) -> None:
        lock = os.open(self._path(name, "lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with given.open("rb") as stdin, said.open("ab") as out:
                with self.log.open("ab") as errors:
                    # The child inherits the lock and holds it while it lives.
                    self._children[name] = subprocess.Popen(  # noqa: S603  # nosec B603
                        argv,
                        stdin=stdin,
                        stdout=out,
                        stderr=errors,
                        start_new_session=True,
                        pass_fds=(lock,),
                    )
        except OSError:
            raise Refusal("engine_missing") from None
        finally:
            os.close(lock)

    def alive(self, name: str) -> bool:
        """When it cannot be told, yes: a second run must never start."""
        if self.mode == SYSTEMD:
            try:
                done = subprocess.run(  # noqa: S603  # nosec B603
                    [  # noqa: S607
                        "systemctl",
                        "show",
                        "--property=ActiveState",
                        "--property=Job",
                        self.unit(name),
                    ],
                    capture_output=True,
                    timeout=30,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                return True
            said = done.stdout.decode("ascii", "replace")
            found = dict(line.partition("=")[::2] for line in said.splitlines())
            # A job still queued will start it.
            return (
                done.returncode != 0
                or bool(found.get("Job"))
                or found.get("ActiveState") not in ("inactive", "failed")
            )
        child = self._children.get(name)
        if child is not None:
            child.poll()
        try:
            lock = os.open(self._path(name, "lock"), os.O_RDWR)
        except FileNotFoundError:
            return False
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(lock)
        return False

    def read(self, name: str, offset: int) -> tuple[list[dict[str, Any]], int]:
        """Whole lines written since `offset`."""
        try:
            with self._path(name, "out").open("rb") as handle:
                handle.seek(offset)
                data = handle.read()
        except FileNotFoundError:
            return [], offset
        whole = data[: data.rfind(b"\n") + 1]
        found = []
        for line in whole.splitlines():
            try:
                said = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(said, dict):
                found.append(said)
        return found, offset + len(whole)

    def discard(self, name: str) -> None:
        for suffix in ("in", "out", "lock"):
            self._path(name, suffix).unlink(missing_ok=True)
        self._children.pop(name, None)
