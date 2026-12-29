"""The database of a new installation: it, its roles and the secrets the image
asks for, in the server's values file.

Run before the first `app prepare`. Made passwords and keys go to that file
only; nothing is printed but names. What is already there is never changed: a
role that exists whose login is not in the file refuses.
"""

from __future__ import annotations

import base64
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final
from urllib.parse import quote, unquote, urlsplit

from ..errors import PreconditionFailed
from ..restore_mark import APP_KEY_ROOT
from .host import Host
from .journal import write_private

#: The login roles every Starter app connects as: role, its setting, attributes.
ROLES: Final[tuple[tuple[str, str, str], ...]] = (
    ("app_admin", "MIGRATION_DATABASE_URL", "BYPASSRLS"),
    ("app_user", "DATABASE_URL", "NOBYPASSRLS"),
    ("platform_api", "PLATFORM_DATABASE_URL", "NOBYPASSRLS"),
    ("outbox_dispatcher", "RELAY_DISPATCHER_DATABASE_URL", "NOBYPASSRLS"),
    # Runs the counting functions only: taking a module off (`removal`).
    ("module_counter", "MODULE_COUNTER_URL", "NOBYPASSRLS"),
)
#: Names with these endings are keys this server may make for itself.
_MADE: Final = ("_SECRET", "_SECRET_KEY")
#: Any of these means the server has a settings encryption key already.
SETTINGS_KEY_NAMES: Final = (
    "SETTINGS_ENCRYPTION_KEY",
    "SETTINGS_ENCRYPTION_KEYS",
    "SETTINGS_ENCRYPTION_KEY_FILE",
)
KEEP_KEYS: Final = (
    "keep a copy of the settings encryption key (in the values file) and of the "
    "app key folder outside this server, apart from the database backups: "
    "without them the stored secrets are lost and a restore is refused"
)


#: Where the description names none.
SIGNER_GROUP: Final = "10002"


@dataclass(frozen=True)
class AppKeys:
    """Where an image's app keys lie, and the group its programs read them as."""

    name: str
    folder: Path
    group: str
    #: A group of the signer's own: the signing folder is read by no other.
    signer_group: str


def app_keys_of(spec: Any) -> AppKeys | None:
    """None for an image whose description names no app."""
    for role in spec.roles:
        said = dict(role.environment)
        if name := said.get("DOTMAC_APP_NAME"):
            folder = said.get("DOTMAC_APP_KEY_DIR") or f"{APP_KEY_ROOT}/{name}"
            group = str(role.security.user or "").partition(":")[2] or "10001"
            own = next((g for r in spec.roles for g in r.security.groups), SIGNER_GROUP)
            return AppKeys(name, Path(folder), group, own)
    return None


def run_app_keys(
    host: Host,
    image: str,
    keys: AppKeys,
    *command: str,
    network: str = "none",
    env_file: Path | None = None,
) -> None:
    """The image's own key command, as root, on the key folder of this server.
    It prints no key."""
    env = () if env_file is None else ("--env-file", str(env_file))
    host.docker(
        "app keys",
        "run",
        "--rm",
        "--user",
        "0:0",
        "--network",
        network,
        "-v",
        f"{keys.folder}:{keys.folder}",
        *env,
        "-e",
        f"DOTMAC_APP_NAME={keys.name}",
        "-e",
        f"DOTMAC_APP_KEY_DIR={keys.folder}",
        image,
        "python",
        "-m",
        "dotmac_kernel.app_keys",
        *command,
        "--web-gid",
        keys.group,
        "--worker-gid",
        keys.group,
        "--signer-gid",
        keys.signer_group,
    )


def missing_key_files(keys: AppKeys) -> bool:
    return not all(
        (keys.folder / part).is_file()
        for part in ("main.key", "web/web.keys", "worker/worker.keys")
    )


def database_records_a_key(host: Host) -> bool:
    name = host.env.db_name
    there = "SELECT 1 WHERE to_regclass('public.app_key_checks') IS NOT NULL"
    if not host.psql(there, database=name):
        return False
    return bool(host.psql("SELECT 1 FROM app_key_checks LIMIT 1", database=name))


def _present(text: str) -> dict[str, str]:
    return dict(
        line.split("=", 1)
        for line in text.splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    )


def _exists(host: Host, what: str, name: str) -> bool:
    column = {"pg_roles": "rolname", "pg_database": "datname"}[what]
    return bool(
        host.psql(
            f"SELECT 1 FROM {what} WHERE {column} = '{name}'"  # noqa: S608  # nosec B608
        )
    )


def init_database(host: Host, wanted: Sequence[str]) -> list[str]:
    """`wanted`: every secret the image declares. Returns those still missing,
    which only a person can give."""
    env = host.env
    try:
        text = env.values.read_text("utf-8")
    except FileNotFoundError:
        text = ""
    except OSError:
        raise PreconditionFailed(
            "the values file cannot be read", code="values"
        ) from None
    values = _present(text)
    added: dict[str, str] = {}
    passwords: dict[str, str] = {}
    for role, setting, _ in ROLES:
        if values.get(setting):
            found = urlsplit(values[setting])
            if found.username == role and found.password:
                passwords[role] = unquote(found.password)
            continue
        if _exists(host, "pg_roles", role):
            raise PreconditionFailed(
                f"the role {role} exists and {setting} is not in the values file",
                code="role_exists",
            )
        passwords[role] = secrets.token_urlsafe(32)
        added[setting] = (
            f"postgresql+psycopg://{role}:{quote(passwords[role], safe='')}"
            f"@{env.db_container}:5432/{env.db_name}"
        )
    for name in wanted:
        if not values.get(name) and name not in added and name.endswith(_MADE):
            added[name] = secrets.token_urlsafe(48)
    if not any(values.get(name) for name in SETTINGS_KEY_NAMES):
        # A Fernet key. Never over one that is there.
        added[SETTINGS_KEY_NAMES[0]] = base64.urlsafe_b64encode(
            secrets.token_bytes(32)
        ).decode()
    if added:
        # Written first: a role made after this can be made again from it.
        if text and not text.endswith("\n"):
            text += "\n"
        write_private(
            env.values, text + "".join(f"{n}={v}\n" for n, v in added.items())
        )
    for role, _, bypass in ROLES:
        if _exists(host, "pg_roles", role):
            continue
        if role not in passwords:
            raise PreconditionFailed(
                f"the values file names no password for {role}", code="values"
            )
        given = passwords[role].replace("'", "''")
        # On standard input, never in an argument.
        host.psql(f"CREATE ROLE {role} LOGIN {bypass} PASSWORD '{given}'")
    if not _exists(host, "pg_database", env.db_name):
        host.psql(f"CREATE DATABASE {env.db_name} OWNER app_admin")
    host.psql("ALTER SCHEMA public OWNER TO app_admin", database=env.db_name)
    values.update(added)
    return sorted(n for n in wanted if not values.get(n))
