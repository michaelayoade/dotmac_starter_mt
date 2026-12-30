"""The job runner as an installed app starts it. The deploy engine hands every
secret to a container as environment; the runner reads a database address only
from a 0400 file (`dsnfile`). So the addresses are written to such files on the
container's own /tmp first, as the development compose file does."""

from __future__ import annotations

import os
import tempfile
from collections.abc import MutableMapping, Sequence
from pathlib import Path

from dotmac_kernel.config import settings

from dotmac_durable_timers import one_job, run

#: Runner argument, the environment name that holds the address.
_ADDRESSES = (
    ("--database-dsn-file", "DATABASE_URL"),
    ("--dispatcher-dsn-file", "RELAY_DISPATCHER_DATABASE_URL"),
)
#: Only where the app has platform jobs: both or neither.
_PLATFORM = (
    ("--platform-dispatcher-dsn-file", "RELAY_PLATFORM_DISPATCHER_DATABASE_URL"),
    ("--platform-database-dsn-file", "PLATFORM_DATABASE_URL"),
)


def dsn_arguments(environ: MutableMapping[str, str]) -> list[str]:
    wanted = list(_ADDRESSES)
    if environ.get(_PLATFORM[0][1]):
        wanted += _PLATFORM
    folder = Path(tempfile.mkdtemp(prefix="dsn-"))
    arguments: list[str] = []
    for option, name in wanted:
        value = environ.get(name, "")
        if not value:
            continue  # the runner refuses and says which
        path = folder / name.lower()
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT, 0o400), "w") as file:
            file.write(value)
        arguments += [option, str(path)]
    # Task processes get what they need from the runner, never the dispatcher's.
    for name in ("RELAY_DISPATCHER_DATABASE_URL", _PLATFORM[0][1]):
        environ.pop(name, None)
    return arguments


def main(assembly: str, source_application: str, argv: Sequence[str]) -> int:
    """``source_application`` is the composition's own name; what the
    installation says goes before it, as in the web start, so that the history
    knows one name for all of an installation's programs."""
    name = settings.source_application.strip() or source_application
    if one_job.asked(argv):  # the check of a deploy: it starts no runner
        return one_job.main(assembly, name, os.environ)
    return run.main(
        [
            "--assembly",
            assembly,
            "--source-application",
            name,
            *dsn_arguments(os.environ),
            *argv,
        ]
    )


__all__ = ["dsn_arguments", "main"]
