"""The root-owned installation configuration.

Everything deployment-specific (container names, database names, paths, the
product's application environment) is a typed parameter in ONE root-owned TOML
file rendered at ship time. It is never hand-authored, never taken from argv,
the environment or a request, and the package names no estate value itself.

The loader refuses a file that is not owned by the trusted uid or that anyone
else can write. The trusted uid is `0` in production; `load_config` takes it as
a parameter only so a test can use its own uid. The command line never exposes
it.
"""

from __future__ import annotations

import dataclasses
import os
import re
import stat
import tomllib
from pathlib import Path
from typing import Any, Final

from . import errors

__all__ = [
    "CONFIG_SCHEMA",
    "DEFAULT_CONFIG_PATH",
    "RecoveryConfig",
    "load_config",
    "read_single_recipient",
    "require_private_directory",
    "require_private_parent",
    "require_trusted_file",
    "validate_identifier",
    "validate_name",
]

CONFIG_SCHEMA: Final = "RecoveryPostgresConfig.v1"

#: Where the installation config lives. A fixed constant: the bindings factory
#: reads this path and nothing selects another one.
DEFAULT_CONFIG_PATH: Final = Path("/etc/dotmac-recovery-postgres/config.toml")

_NAME: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_IDENT: Final = re.compile(r"^[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)?$")
_ENV_NAME: Final = re.compile(r"^[A-Z_][A-Z0-9_]*$")

_ALLOWED_KEYS: Final = frozenset(
    {
        "schema",
        "bundle_root",
        "serving_container",
        "serving_denylist",
        "database",
        "superuser",
        "migration_version_tables",
        "age_binary",
        "docker_binary",
        "recipient_file",
        "identity_file",
        "run_dir",
        "rehearsal_cpus",
        "rehearsal_memory",
        "rehearsal_pids",
        "ready_timeout_seconds",
        "must_be_absent",
        "must_be_empty_dirs",
        "capture_disk_factor",
        "capture_lock_wait_timeout_seconds",
        "app_env",
        "app_command",
        "readiness_command",
    }
)


def validate_name(value: str, *, what: str) -> str:
    """A plain object name (container, database, role): no leading dash, no space."""
    if not _NAME.fullmatch(value):
        raise errors.refuse(errors.CONFIG_INVALID, f"{what} is not a plain name")
    return value


def validate_identifier(value: str, *, what: str) -> str:
    """A SQL identifier we are willing to splice (optionally schema-qualified)."""
    if not _IDENT.fullmatch(value):
        raise errors.refuse(
            errors.CONFIG_INVALID,
            f"{what} must be a lower-case SQL identifier, optionally "
            "schema-qualified",
        )
    return value


@dataclasses.dataclass(frozen=True, slots=True)
class RecoveryConfig:
    bundle_root: Path
    serving_container: str
    database: str
    superuser: str = "postgres"
    serving_denylist: tuple[str, ...] = ()
    migration_version_tables: tuple[str, ...] = ("alembic_version",)
    age_binary: str = "age"
    docker_binary: str = "docker"
    recipient_file: Path | None = None
    identity_file: Path | None = None
    run_dir: Path = Path("/run")
    rehearsal_cpus: str = "1.0"
    rehearsal_memory: str = "1g"
    rehearsal_pids: int = 512
    ready_timeout_seconds: int = 120
    must_be_absent: tuple[Path, ...] = ()
    must_be_empty_dirs: tuple[Path, ...] = ()
    capture_disk_factor: int = 3
    capture_lock_wait_timeout_seconds: int = 60
    app_env: tuple[tuple[str, str], ...] = ()
    app_command: tuple[str, ...] = ()
    readiness_command: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for what, value in (
            ("serving_container", self.serving_container),
            ("database", self.database),
            ("superuser", self.superuser),
        ):
            if not _NAME.fullmatch(value):
                raise errors.refuse(
                    errors.CONFIG_INVALID, f"{what} is not a plain name"
                )
        if self.serving_container not in self.denied_names:
            raise errors.refuse(  # pragma: no cover - denied_names adds it
                errors.CONFIG_INVALID, "serving container missing from deny-list"
            )
        for table in self.migration_version_tables:
            validate_identifier(table, what="migration_version_tables entry")
        if not self.migration_version_tables:
            raise errors.refuse(
                errors.CONFIG_INVALID,
                "at least one migration version table is required",
            )
        if not 1 <= self.capture_lock_wait_timeout_seconds <= 3600:
            raise errors.refuse(
                errors.CONFIG_INVALID,
                "capture_lock_wait_timeout_seconds must be between 1 and 3600",
            )
        if self.capture_disk_factor < 1:
            raise errors.refuse(
                errors.CONFIG_INVALID, "capture_disk_factor must be >= 1"
            )
        for key, _ in self.app_env:
            if not _ENV_NAME.fullmatch(key):
                raise errors.refuse(
                    errors.CONFIG_INVALID, "app_env key is not an env name"
                )

    @property
    def denied_names(self) -> frozenset[str]:
        """Every name the rehearsal effects must never act on."""
        return frozenset({self.serving_container, *self.serving_denylist})


def _check_trusted(path: Path, *, trusted_uid: int) -> None:
    try:
        info = path.stat()
    except OSError as exc:
        raise errors.refuse(
            errors.CONFIG_UNTRUSTED, f"installation config {path} is unreadable"
        ) from exc
    if not stat.S_ISREG(info.st_mode):
        raise errors.refuse(
            errors.CONFIG_UNTRUSTED, "installation config is not a file"
        )
    if info.st_uid != trusted_uid:
        raise errors.refuse(
            errors.CONFIG_UNTRUSTED,
            "installation config is not owned by the trusted owner",
        )
    if info.st_mode & 0o022:
        raise errors.refuse(
            errors.CONFIG_UNTRUSTED,
            "installation config is group- or world-writable",
        )


def require_private_directory(path: Path, *, trusted_uid: int, what: str) -> None:
    """The bundle root must exist, belong to the trusted owner and be 0700."""
    try:
        info = path.stat()
    except OSError as exc:
        raise errors.refuse(errors.BUNDLE_ROOT_UNSAFE, f"{what} is absent") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise errors.refuse(errors.BUNDLE_ROOT_UNSAFE, f"{what} is not a directory")
    if info.st_uid != trusted_uid:
        raise errors.refuse(
            errors.BUNDLE_ROOT_UNSAFE, f"{what} is not owned by the trusted owner"
        )
    if info.st_mode & 0o077:
        raise errors.refuse(
            errors.BUNDLE_ROOT_UNSAFE,
            f"{what} is readable or writable beyond its owner",
        )
    if os.path.islink(path):
        raise errors.refuse(errors.BUNDLE_ROOT_UNSAFE, f"{what} is a symlink")


def require_trusted_file(
    path: Path, *, trusted_uid: int, what: str, private: bool = False
) -> None:
    """A file we read key-related input from: ours, and not writable by others.

    `private=True` (an identity) also refuses any group or other READ bit.
    """
    try:
        info = path.stat()
    except OSError as exc:
        raise errors.refuse(errors.CONFIG_UNTRUSTED, f"{what} is unreadable") from exc
    if not stat.S_ISREG(info.st_mode) or os.path.islink(path):
        raise errors.refuse(errors.CONFIG_UNTRUSTED, f"{what} is not a plain file")
    if info.st_uid != trusted_uid:
        raise errors.refuse(
            errors.CONFIG_UNTRUSTED, f"{what} is not owned by the trusted owner"
        )
    forbidden = 0o077 if private else 0o022
    if info.st_mode & forbidden:
        raise errors.refuse(
            errors.CONFIG_UNTRUSTED,
            f"{what} is accessible beyond what its role allows",
        )


def read_single_recipient(path: Path, *, trusted_uid: int) -> str:
    """The ONE age recipient in the recipients file, or refuse.

    A replaced or appended `age1...` line would silently add a decryptor and void
    the crypto-shred guarantee, so the file is trust-checked and must hold
    exactly one recipient. The (public) recipient is recorded in custody.
    """
    require_trusted_file(path, trusted_uid=trusted_uid, what="recipients file")
    lines = [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if len(lines) != 1 or not re.fullmatch(r"age1[02-9ac-hj-np-z]{58}", lines[0]):
        raise errors.refuse(
            errors.CONFIG_INVALID,
            "the recipients file must hold exactly one native X25519 age recipient "
            "(no plugin recipient)",
        )
    return lines[0]


def _tuple_str(raw: Any, key: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise errors.refuse(errors.CONFIG_INVALID, f"{key} must be a list of strings")
    return tuple(raw)


def load_config(
    path: Path | str = DEFAULT_CONFIG_PATH, *, trusted_uid: int = 0
) -> RecoveryConfig:
    """Read and validate the installation config, or refuse."""
    file = Path(path)
    _check_trusted(file, trusted_uid=trusted_uid)
    try:
        data = tomllib.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise errors.refuse(
            errors.CONFIG_INVALID, "installation config is not valid TOML"
        ) from exc
    unknown = sorted(set(data) - _ALLOWED_KEYS)
    if unknown:
        raise errors.refuse(
            errors.CONFIG_INVALID, f"unknown installation config key(s): {unknown}"
        )
    if data.get("schema") != CONFIG_SCHEMA:
        raise errors.refuse(errors.CONFIG_INVALID, f"expected schema {CONFIG_SCHEMA}")
    for required in ("bundle_root", "serving_container", "database"):
        if not isinstance(data.get(required), str):
            raise errors.refuse(errors.CONFIG_INVALID, f"{required} is required")
    env_raw = data.get("app_env") or {}
    if not isinstance(env_raw, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in env_raw.items()
    ):
        raise errors.refuse(errors.CONFIG_INVALID, "app_env must be a table of strings")
    optional_paths: dict[str, Any] = {}
    for key in ("recipient_file", "identity_file", "run_dir"):
        if key in data:
            if not isinstance(data[key], str):
                raise errors.refuse(
                    errors.CONFIG_INVALID, f"{key} must be a path string"
                )
            optional_paths[key] = Path(data[key])
    scalars: dict[str, Any] = {}
    for key in (
        "superuser",
        "age_binary",
        "docker_binary",
        "rehearsal_cpus",
        "rehearsal_memory",
    ):
        if key in data:
            if not isinstance(data[key], str):
                raise errors.refuse(errors.CONFIG_INVALID, f"{key} must be a string")
            scalars[key] = data[key]
    for key in (
        "rehearsal_pids",
        "ready_timeout_seconds",
        "capture_disk_factor",
        "capture_lock_wait_timeout_seconds",
    ):
        if key in data:
            if not isinstance(data[key], int) or isinstance(data[key], bool):
                raise errors.refuse(errors.CONFIG_INVALID, f"{key} must be an integer")
            scalars[key] = data[key]
    return RecoveryConfig(
        bundle_root=Path(data["bundle_root"]),
        serving_container=data["serving_container"],
        database=data["database"],
        serving_denylist=_tuple_str(data.get("serving_denylist"), "serving_denylist"),
        migration_version_tables=_tuple_str(
            data.get("migration_version_tables"), "migration_version_tables"
        )
        or ("alembic_version",),
        must_be_absent=tuple(
            Path(p) for p in _tuple_str(data.get("must_be_absent"), "must_be_absent")
        ),
        must_be_empty_dirs=tuple(
            Path(p)
            for p in _tuple_str(data.get("must_be_empty_dirs"), "must_be_empty_dirs")
        ),
        app_env=tuple(sorted(env_raw.items())),
        app_command=_tuple_str(data.get("app_command"), "app_command"),
        readiness_command=_tuple_str(
            data.get("readiness_command"), "readiness_command"
        ),
        **optional_paths,
        **scalars,
    )


def require_private_parent(path: Path, *, trusted_uid: int, what: str) -> None:
    """The directory holding a file read by PATH must itself be private, so the
    file cannot be swapped between its check and its use."""
    require_private_directory(path.parent, trusted_uid=trusted_uid, what=what)
