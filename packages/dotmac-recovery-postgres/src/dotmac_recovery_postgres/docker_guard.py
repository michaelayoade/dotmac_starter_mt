"""The docker CLI, behind a guard that can only reach this run's own objects.

Every container, volume and network this package touches carries the label
`dotmac.recovery_rehearsal.run=<run_id>` AND a name starting
`dr-rehearsal-<run_id>-`. Any argv that would act on an object lacking either,
or whose name is on the configured serving deny-list, is refused BEFORE a
process is started. The guard is argv inspection on purpose: it sits at the one
place every effect passes through, so a later method cannot bypass it by
forgetting to ask.

Allowed verbs are a closed list, and `run` takes a closed list of flags.
There is no `pull`, no `build`, no `push`, no `network connect`, no `cp` and
no `-p`/`--publish`: a rehearsal target has no way to acquire an image or a
port.
"""

from __future__ import annotations

import os
import re
import subprocess  # nosec B404 -- argv lists, shell=False
from collections.abc import Callable, Sequence
from pathlib import Path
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


#: `docker run` flags that take a value, and are the ONLY ones permitted.
_RUN_VALUE_FLAGS: Final = frozenset(
    {
        "--name",
        "--label",
        "--network",
        "--env-file",
        "--cpus",
        "--memory",
        "--pids-limit",
        "--security-opt",
        "--cap-drop",
        "--cap-add",
        "--mount",
    }
)
#: The capabilities the PostgreSQL entrypoint needs to chown/chmod and drop to
#: the postgres user. Nothing else may be added.
_ALLOWED_CAPS: Final = frozenset(
    {"CHOWN", "SETUID", "SETGID", "FOWNER", "DAC_OVERRIDE"}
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
        env_dir: Path | None = None,
    ) -> None:
        if not _RUN_ID.fullmatch(run_id):
            raise errors.refuse(errors.CONFIG_INVALID, "run id is malformed")
        self._binary = binary
        self.run_id = run_id
        self._denied = denied
        self._runner = runner
        self._env_dir = env_dir
        self._created_volumes: set[str] = set()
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
        if verb == ("volume", "create"):
            if f"{LABEL_KEY}={self.run_id}" not in rest:
                raise errors.refuse(
                    errors.OBJECT_NOT_OURS, "a volume must carry the run label"
                )
            self._created_volumes.update(names)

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
        """A `run` is checked against an ALLOW-LIST of flags, not a block-list.

        Every flag before the image must be one of the listed ones with an
        acceptable value; anything else (host mounts, `--network=host`, `--pid`,
        `--ipc`, `--userns`, `--device`, `--volume`, an unlisted capability, an
        `=`-spelled flag) is refused. The command after the image is the
        caller's own configured argv and is not interpreted.
        """
        seen: dict[str, str] = {}
        index = 0
        image_at = -1
        while index < len(rest):
            item = rest[index]
            if item == "-d":
                index += 1
                continue
            if not item.startswith("-"):
                image_at = index
                break
            if "=" in item or item not in _RUN_VALUE_FLAGS:
                raise errors.refuse(
                    errors.OBJECT_NOT_OURS, f"docker run flag {item!r} is not permitted"
                )
            if index + 1 >= len(rest):
                raise errors.refuse(errors.OBJECT_NOT_OURS, f"{item} has no value")
            value = rest[index + 1]
            self._check_run_flag(item, value)
            seen[item] = value
            index += 2
        if image_at < 0:
            raise errors.refuse(errors.OBJECT_NOT_OURS, "a container needs an image")
        if "--name" not in seen:
            raise errors.refuse(errors.OBJECT_NOT_OURS, "a container must be named")
        if seen.get("--label") != self.label:
            raise errors.refuse(
                errors.OBJECT_NOT_OURS, "a container must carry the run label"
            )
        if "--network" not in seen:
            raise errors.refuse(
                errors.OBJECT_NOT_OURS, "a container must set --network"
            )

    def _check_run_flag(self, flag: str, value: str) -> None:
        if flag == "--name":
            self._require_ours(value)
        elif flag == "--label":
            if value != self.label:
                raise errors.refuse(
                    errors.OBJECT_NOT_OURS, "only this run's label is permitted"
                )
        elif flag == "--network":
            if value == "none":
                return
            if value.startswith("container:") and value.removeprefix(
                "container:"
            ).startswith(self.prefix):
                self._require_ours(value.removeprefix("container:"))
                return
            raise errors.refuse(
                errors.OBJECT_NOT_OURS,
                "a rehearsal container joins no network but its own target's",
            )
        elif flag == "--cap-drop":
            if value != "ALL":
                raise errors.refuse(errors.OBJECT_NOT_OURS, "only --cap-drop ALL")
        elif flag == "--cap-add":
            if value not in _ALLOWED_CAPS:
                raise errors.refuse(
                    errors.OBJECT_NOT_OURS, f"capability {value!r} is not permitted"
                )
        elif flag == "--security-opt":
            if value != "no-new-privileges":
                raise errors.refuse(
                    errors.OBJECT_NOT_OURS, "only no-new-privileges is permitted"
                )
        elif flag == "--env-file":
            self._check_env_file(value)
        elif flag == "--mount":
            # a named volume of THIS run only: never a bind, tmpfs or host path
            fields = dict(
                part.split("=", 1) for part in value.split(",") if "=" in part
            )
            if (
                fields.get("type") != "volume"
                or not fields.get("src", "").startswith(self.prefix)
                or set(fields) - {"type", "src", "dst"}
            ):
                raise errors.refuse(
                    errors.OBJECT_NOT_OURS,
                    "only a named volume of this run may be mounted",
                )
            self._require_ours(fields["src"])
            if fields["src"] not in self._created_volumes:
                # docker would auto-create an UNLABELLED volume for an unknown
                # name, which the label-filtered residue count would not see.
                raise errors.refuse(
                    errors.OBJECT_NOT_OURS,
                    "a mount may name only a volume this run created and labelled",
                )

    def _check_env_file(self, value: str) -> None:
        if self._env_dir is None:
            raise errors.refuse(errors.OBJECT_NOT_OURS, "--env-file is not permitted")
        path = Path(value)
        if (
            not path.is_absolute()
            or ".." in path.parts
            or os.path.realpath(path.parent) != os.path.realpath(self._env_dir)
        ):
            raise errors.refuse(
                errors.OBJECT_NOT_OURS,
                "--env-file must sit directly inside the run's private directory",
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
