"""The deploy engine, through its command line. The agent imports none of it.

An order goes to `app carry-out`: the fields as JSON on standard input, never as
arguments; step lines and then one finish report on standard output. There is no
shell. The engine's other output stays here.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from .refusal import Refusal
from .run import bounded

REVISION_LABEL = "org.opencontainers.image.revision"


class Engine:
    def __init__(
        self,
        command: tuple[str, ...],
        server_file: Path,
        docker: str,
        log: Path,
    ) -> None:
        self.command = command
        self.server_file = server_file
        self.docker = docker
        self.log = log

    def _argv(self, order: str, env: str, *extra: str) -> list[str]:
        argv = [*self.command, "app", order, "--env", env]
        return [*argv, "--server", str(self.server_file), *extra]

    def status(self, env: str) -> dict[str, Any]:
        try:
            done = subprocess.run(  # noqa: S603  # nosec B603
                self._argv("status", env), capture_output=True, timeout=60, check=False
            )
            state = json.loads(done.stdout)
            if done.returncode != 0 or "current" not in state:
                raise ValueError
        except (OSError, subprocess.SubprocessError, ValueError, TypeError):
            raise Refusal("engine_status") from None
        return dict(state)

    def carry_out_argv(self, env: str) -> list[str]:
        """The order goes on standard input, never in the arguments."""
        return self._argv("carry-out", env)

    def local(self, order: str, env: str, *extra: str) -> str:
        """An order typed on the server: the engine's result word."""
        with bounded(self.log).open("ab") as errors:
            try:
                done = subprocess.run(  # noqa: S603  # nosec B603
                    self._argv(order, env, *extra, "--execute"),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=errors,
                    check=False,
                )
            except OSError:
                return "engine_missing"
        try:
            word = json.loads(done.stdout)["result"]
        except (ValueError, KeyError, TypeError):
            # `adopt` prints what it recorded, with no result word.
            return "succeeded" if done.returncode == 0 else "engine_refused"
        return str(word)

    def revision(self, image: str) -> str:
        """The commit the image says it was built from."""
        self._docker("pull", "-q", image)
        found = json.loads(self._docker("image", "inspect", image))
        label = ((found[0].get("Config") or {}).get("Labels") or {}).get(
            REVISION_LABEL, ""
        )
        if len(label) != 40 or set(label) - set("0123456789abcdef"):
            raise Refusal("image_label")
        return str(label)

    def _docker(self, *args: str) -> str:
        try:
            done = subprocess.run(  # noqa: S603  # nosec B603
                [self.docker, *args], capture_output=True, timeout=1800, check=False
            )
        except (OSError, subprocess.SubprocessError):
            raise Refusal("image_unavailable") from None
        if done.returncode != 0:
            raise Refusal("image_unavailable")
        return done.stdout.decode("utf-8", "replace")
