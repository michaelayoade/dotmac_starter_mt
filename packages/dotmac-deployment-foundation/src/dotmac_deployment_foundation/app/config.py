"""The server's own files. Root-owned on a server; the order cannot change them.

`server.toml` names the state folder, the accepted build signer and the allowed
environments. Each environment folder holds `environment.toml` and the values
file. There is no switch that skips the signature check.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..dataset_backup import DEFAULT_ROOT
from ..errors import PreconditionFailed, SpecError

DEFAULT_SERVER = "/etc/dotmac-deploy/server.toml"
_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_DB = re.compile(r"^[a-z_][a-z0-9_]{0,40}$")
_CONTAINER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


@dataclass(frozen=True, slots=True)
class Signer:
    """Our build signer: a public key, or a GitHub identity and issuer."""

    cosign: tuple[str, ...]
    key: str = ""
    identity: str = ""
    issuer: str = ""
    options: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Server:
    state_dir: Path
    docker: str
    signer: Signer
    environments: Mapping[str, Path]
    #: The shared backup's folder: scheduled and deploy runs share it and its lock.
    backup_root: Path = DEFAULT_ROOT


@dataclass(frozen=True, slots=True)
class Environment:
    name: str
    product: str
    folder: Path
    values: Path
    network: str
    db_container: str
    db_name: str
    db_user: str
    ports: tuple[int, int]
    proxy_file: Path
    proxy_reload: tuple[str, ...]
    #: The host Nginx reaches the app's published ports on.
    proxy_upstream: str = "127.0.0.1"
    prepare_valid_hours: int = 24
    watch_seconds: int = 60
    ready_seconds: int = 180
    migrate_seconds: int = 3600
    backup_seconds: int = 3600
    check_seconds: int = 120
    keep_failed_days: int = 7
    keep_failed_count: int = 3
    #: A backup stays this long after the deploy, restore or go-back using it.
    keep_backup_days: int = 14
    lock_wait_seconds: int = 7200
    reserve_bytes: int = 1024**3
    memory_reserve_bytes: int = 256 * 1024**2
    #: Further datasets beside `[database]`: code to (container, database, user).
    datasets: Mapping[str, tuple[str, str, str]] = field(default_factory=dict)
    #: Declared volume to the Docker volume that holds it here, where that is not
    #: `<environment>_<volume>`: an app that already runs keeps its own.
    volumes: Mapping[str, str] = field(default_factory=dict)
    #: The app's key folder here, where a restore leaves its mark. Empty is
    #: ``/etc/dotmac/app-keys/<product>``.
    app_key_dir: str = ""

    def volume(self, code: str) -> str:
        """The Docker volume that holds the roles' volume ``code`` here."""
        return self.volumes.get(code, f"{self.name}_{code}")

    @property
    def web_projects(self) -> tuple[str, str]:
        """The two Compose projects the pages take turns in."""
        return (f"{self.name}-web-a", f"{self.name}-web-b")

    @property
    def work_project(self) -> str:
        return f"{self.name}-work"


def _read(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text("utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise SpecError(
            f"cannot be read: {type(exc).__name__}", where=str(path)
        ) from None


def _need(table: Mapping[str, Any], key: str, kind: type, where: Path) -> Any:
    value = table.get(key)
    if not isinstance(value, kind) or isinstance(value, bool):
        raise SpecError(
            f"{key} is missing or is not a {kind.__name__}", where=str(where)
        )
    return value


def _matching(value: str, pattern: re.Pattern[str], what: str, where: Path) -> str:
    if not pattern.match(value):
        raise SpecError(f"{what} is not a plain name", where=str(where))
    return value


def load_server(path: Path) -> Server:
    data = _read(path)
    signer = _need(data, "signer", dict, path)
    cosign = _need(signer, "cosign", list, path)
    key, identity = signer.get("key", ""), signer.get("identity", "")
    issuer = signer.get("issuer", "")
    if not cosign or bool(key) == bool(identity) or bool(identity) != bool(issuer):
        raise SpecError(
            "signer needs cosign and either key, or identity with issuer",
            where=str(path),
        )
    environments = _need(data, "environments", dict, path)
    if clash := sorted(n for n in environments if f"{n}-trial" in environments):
        raise SpecError(
            f"environment {clash[0]!r} and {clash[0]!r}-trial would share the "
            "trial's container names",
            where=str(path),
        )
    if len(set(environments.values())) != len(environments):
        raise SpecError("two environments use one folder", where=str(path))
    return Server(
        state_dir=Path(_need(data, "state_dir", str, path)),
        docker=_need(data, "docker", str, path),
        signer=Signer(
            tuple(cosign), key, identity, issuer, tuple(signer.get("options", ()))
        ),
        backup_root=Path(data.get("backup_root", DEFAULT_ROOT)),
        environments={
            _matching(name, _NAME, "environment", path): Path(folder)
            for name, folder in environments.items()
        },
    )


def load_environment(server: Server, name: str) -> Environment:
    """One environment, refused when it would share something with another."""
    found = read_environment(server, name)
    for other in server.environments:
        if other == name:
            continue
        try:
            beside = read_environment(server, other)
        except (SpecError, PreconditionFailed):
            continue  # it cannot be deployed either
        shared = [
            what
            for what, mine, theirs in (
                ("a port", set(found.ports), set(beside.ports)),
                ("the proxy file", {found.proxy_file}, {beside.proxy_file}),
                (
                    "a database",
                    {(found.db_container, found.db_name)},
                    {(beside.db_container, beside.db_name)},
                ),
                ("a volume", set(found.volumes.values()), set(beside.volumes.values())),
            )
            if mine & theirs
        ]
        if shared:
            raise PreconditionFailed(
                f"environments {name!r} and {other!r} share {', '.join(shared)}",
                code="environment_clash",
            )
    return found


def require_one_installation(server: Server, found: Environment) -> None:
    """One installation of a product on a server: its image names the folder of
    its keys, so a second one would take over the first one's."""
    for other, folder in sorted(server.environments.items()):
        path = folder / "environment.toml"
        if other == found.name or not path.exists():
            continue
        try:
            product = _need(_read(path), "product", str, path)
        except SpecError:
            raise PreconditionFailed(
                f"which product environment {other!r} is can't be read, so it is "
                f"not known whether {found.product!r} is on this server already",
                code="product_unknown",
            ) from None
        if product == found.product:
            raise PreconditionFailed(
                f"this server has {found.product!r} listed already, as {other!r}. "
                "Both would use one folder of keys, so the second one needs a "
                "server of its own",
                code="product_installed",
            )


def read_environment(server: Server, name: str) -> Environment:
    """One environment as its file says it; what stands beside it isn't asked."""
    if name not in server.environments:
        raise PreconditionFailed(
            f"environment {name!r} is not allowed on this server",
            code="environment_not_allowed",
        )
    folder = server.environments[name]
    path = folder / "environment.toml"
    data = _read(path)
    database = _need(data, "database", dict, path)
    web = _need(data, "web", dict, path)
    proxy = _need(data, "proxy", dict, path)
    ports = _need(web, "ports", list, path)
    if len(ports) != 2 or ports[0] == ports[1]:
        raise SpecError("web.ports needs two different ports", where=str(path))
    settings = data.get("settings", {})
    datasets = {}
    for code, table in data.get("datasets", {}).items():
        datasets[code] = (
            _matching(
                _need(table, "container", str, path), _CONTAINER, "container", path
            ),
            _matching(_need(table, "name", str, path), _DB, "database", path),
            _matching(table.get("user", "postgres"), _DB, "user", path),
        )
    volumes = {
        code: _matching(name, _CONTAINER, "volume", path)
        for code, name in data.get("volumes", {}).items()
    }
    known = {
        f
        for f in Environment.__slots__
        if f.endswith(("_hours", "_seconds", "_days", "_bytes", "_count"))
    }
    if unknown := set(settings) - known:
        raise SpecError(f"unknown setting(s) {sorted(unknown)}", where=str(path))
    if any(not isinstance(v, int) or v < 0 for v in settings.values()):
        raise SpecError("settings are whole numbers, 0 or more", where=str(path))
    return Environment(
        name=name,
        product=_matching(_need(data, "product", str, path), _NAME, "product", path),
        folder=folder,
        values=folder / _need(data, "values", str, path),
        network=_matching(
            _need(data, "network", str, path), _CONTAINER, "network", path
        ),
        db_container=_matching(
            _need(database, "container", str, path), _CONTAINER, "container", path
        ),
        db_name=_matching(_need(database, "name", str, path), _DB, "database", path),
        db_user=_matching(database.get("user", "postgres"), _DB, "user", path),
        ports=(int(ports[0]), int(ports[1])),
        proxy_file=Path(_need(proxy, "file", str, path)),
        proxy_reload=tuple(_need(proxy, "reload", list, path)),
        proxy_upstream=_matching(
            proxy.get("upstream", "127.0.0.1"), _CONTAINER, "upstream", path
        ),
        datasets=datasets,
        volumes=volumes,
        app_key_dir=str(data.get("app_key_dir", "")),
        **settings,
    )
