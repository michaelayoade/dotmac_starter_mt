"""The docker CLI, behind a guard that can only reach this run's own objects.

Every container, volume and network this package touches carries the label
`dotmac.recovery_rehearsal.run=<run_id>` AND a name starting
`dr-rehearsal-<run_id>-`. Any argv that would act on an object lacking either,
or whose name is on the configured serving deny-list, is refused BEFORE a
process is started. The guard is argv inspection on purpose: it sits at the one
place every effect passes through, so a later method cannot bypass it by
forgetting to ask.

Allowed verbs are a closed list. There is no `pull`, no `build`, no `push`, no
`network connect`, no `cp` and no `-p`/`--publish`: a rehearsal target has no way
to acquire an image or a port.
"""

from __future__ import annotations

import re
import subprocess  # nosec B404 -- argv lists, shell=False
from collections.abc import Callable, Sequence
from typing import Final

from . import errors

__all__ = [
    "LABEL_KEY",
    "NAME_PREFIX",
    "DockerGuard",
    "Runner",
    "default_runner",
]

LABEL_KEY: Final = "dotmac.recovery_rehearsal.run"
NAME_PREFIX: Final = "dr-rehearsal-"

Runner = Callable[[Sequence[str], bytes | None], "subprocess.CompletedProcess[bytes]"]

_RUN_ID: Final = re.compile(r"^[0-9a-f]{8,32}$")

#: verb tuples permitted, with the argument positions that name objects.
_ALLOWED: Final[frozenset[tuple[str, ...]]] = frozenset(
    {
        ("run",),
        ("exec",),
        ("rm",),
        ("logs",),
        ("inspect",),
        ("ps",),
        ("image", "inspect"),
        ("volume", "create"),
        ("volume", "rm"),
        ("volume", "ls"),
        ("network", "ls"),
    }
)
_FORBIDDEN_FLAGS: Final = frozenset(
    {"-p", "--publish", "-P", "--publish-all", "--privileged", "--pid=host"}
)
#: flags of each verb that take a value (so the next token is not an object).
_VALUE_FLAGS: Final = frozenset(
    {
        "--format",
        "--filter",
        "--label",
        "--name",
        "--network",
        "--env-file",
        "-e",
        "--env",
        "--cpus",
        "--memory",
        "--pids-limit",
        "--cap-drop",
        "--cap-add",
        "--security-opt",
        "--mount",
        "--tmpfs",
        "--user",
        "-u",
        "--tail",
    }
)


def default_runner(
    argv: Sequence[str], data: bytes | None
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(  # noqa: S603  # nosec B603 -- argv list, shell=False
        list(argv), input=data, capture_output=True, check=False
    )


class DockerGuard:
    """Validate then run a docker argv. `binary` is resolved by the caller."""

    def __init__(
        self,
        binary: str,
        *,
        run_id: str,
        denied: frozenset[str],
        runner: Runner = default_runner,
    ) -> None:
        if not _RUN_ID.fullmatch(run_id):
            raise errors.refuse(errors.CONFIG_INVALID, "run id is malformed")
        self._binary = binary
        self.run_id = run_id
        self._denied = denied
        self._runner = runner
        self.label = f"{LABEL_KEY}={run_id}"
        self.prefix = f"{NAME_PREFIX}{run_id}-"

    def name(self, role: str) -> str:
        return f"{self.prefix}{role}"

    # ── validation ──────────────────────────────────────────────────────────

    def _require_ours(self, name: str) -> None:
        if name in self._denied:
            raise errors.refuse(
                errors.OBJECT_DENIED, "refusing to act on a deny-listed object"
            )
        if not name.startswith(self.prefix):
            raise errors.refuse(
                errors.OBJECT_NOT_OURS,
                "refusing to act on an object outside this rehearsal run",
            )

    def validate(self, argv: Sequence[str]) -> None:
        """Refuse any argv that could act outside this run's own objects."""
        tokens = list(argv)
        verb: tuple[str, ...] = (tokens[0],) if tokens else ()
        if len(tokens) > 1 and tokens[0] in {"image", "volume", "network"}:
            verb = (tokens[0], tokens[1])
        if verb not in _ALLOWED:
            raise errors.refuse(
                errors.OBJECT_NOT_OURS,
                f"docker verb {' '.join(verb)!r} is not permitted",
            )
        rest = tokens[len(verb) :]
        if _FORBIDDEN_FLAGS & set(rest):
            raise errors.refuse(
                errors.OBJECT_NOT_OURS,
                "a publishing or privileged flag is not permitted",
            )
        if verb == ("run",):
            self._validate_run(rest)
            return
        if verb in (("ps",), ("volume", "ls"), ("network", "ls")):
            if f"label={self.label}" not in rest:
                raise errors.refuse(
                    errors.OBJECT_NOT_OURS,
                    "a listing must be filtered to this run's label",
                )
            return
        if verb == ("image", "inspect"):
            return  # reads an image the operator already loaded; never an object we own
        # exec / rm / logs / inspect / volume create|rm: positional names
        names = self._positionals(rest, skip_after_container=verb == ("exec",))
        if not names:
            raise errors.refuse(errors.OBJECT_NOT_OURS, "no object named")
        for name in names:
            self._require_ours(name)
        if verb == ("volume", "create") and f"{LABEL_KEY}={self.run_id}" not in rest:
            raise errors.refuse(
                errors.OBJECT_NOT_OURS, "a volume must carry the run label"
            )

    def _positionals(
        self, rest: Sequence[str], *, skip_after_container: bool
    ) -> list[str]:
        names: list[str] = []
        skip = False
        for token in rest:
            if skip:
                skip = False
                continue
            if token in _VALUE_FLAGS:
                skip = True
                continue
            if token.startswith("-"):
                continue
            names.append(token)
            if skip_after_container:
                # `docker exec [opts] CONTAINER cmd...`: only the first names an object
                break
        return names

    def _validate_run(self, rest: Sequence[str]) -> None:
        if "--label" not in rest or self.label not in rest:
            raise errors.refuse(
                errors.OBJECT_NOT_OURS, "a container must carry the run label"
            )
        try:
            name = rest[list(rest).index("--name") + 1]
        except (ValueError, IndexError) as exc:
            raise errors.refuse(
                errors.OBJECT_NOT_OURS, "a container must be named"
            ) from exc
        self._require_ours(name)
        for index, item in enumerate(rest):
            if item == "--network" and index + 1 < len(rest):
                target = rest[index + 1]
                if target == "none":
                    continue
                if target.startswith("container:") and target.removeprefix(
                    "container:"
                ).startswith(self.prefix):
                    self._require_ours(target.removeprefix("container:"))
                    continue
                raise errors.refuse(
                    errors.OBJECT_NOT_OURS,
                    "a rehearsal container joins no network but its own target's",
                )
        if "--network" not in rest:
            raise errors.refuse(
                errors.OBJECT_NOT_OURS, "a container must set --network"
            )

    # ── execution ───────────────────────────────────────────────────────────

    def run(
        self, argv: Sequence[str], data: bytes | None = None
    ) -> subprocess.CompletedProcess[bytes]:
        self.validate(argv)
        return self._runner([self._binary, *argv], data)

    def popen_argv(self, argv: Sequence[str]) -> list[str]:
        """Validated full argv for a caller that needs pipes (`exec`)."""
        self.validate(argv)
        return [self._binary, *argv]
