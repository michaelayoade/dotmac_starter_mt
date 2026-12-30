"""The small program systemd starts. It runs the current agent and takes an
update back when the new one has made no contact in time. Updates never replace
this file.
"""

from __future__ import annotations

import argparse
import logging
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from . import update
from .config import DEFAULT_PATH, ServerFile, load
from .refusal import Refusal

LOG = logging.getLogger("dotmac.launcher")


def supervise(
    server: ServerFile,
    command: Callable[[Path], list[str]],
    *,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Run the current release once; return when it exits or is taken back."""
    update.revert_if_overdue(server, clock)
    current = (update.releases(server) / "current").resolve()
    child = subprocess.Popen(command(current))  # noqa: S603  # nosec B603
    try:
        while child.poll() is None:
            if update.revert_if_overdue(server, clock):
                LOG.warning("the new agent made no contact; the old one returns")
                break
            if (update.releases(server) / "current").resolve() != current:
                break  # switched by an update or on the server
            sleep(1)
    finally:
        if child.poll() is None:
            child.kill()  # a deploy runs apart and is found again
        child.wait()
    return child.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dotmac-launcher")
    parser.add_argument("--server", type=Path, default=DEFAULT_PATH)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    while True:
        try:
            supervise(
                load(args.server),
                lambda release: [
                    sys.executable,
                    str(release),
                    "run",
                    "--server",
                    str(args.server),
                ],
            )
        except (Refusal, OSError) as exc:
            LOG.error("launcher: %s", getattr(exc, "code", type(exc).__name__))
        time.sleep(5)


if __name__ == "__main__":
    raise SystemExit(main())
