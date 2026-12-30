"""What an image's compose file may ask of this server.

The engine does not run the image's file. It reads the model `docker compose
config` makes of it, refuses by name anything outside the lists below, and runs
a file it writes itself from what is left. What was checked is what runs.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..errors import PreconditionFailed
from ..restore_mark import APP_KEY_ROOT
from ..spec import Role
from .install import app_keys_of
from .release import Release

#: The whole of what a service may say.
SERVICE_KEYS = frozenset(
    {
        "cap_drop",
        "command",
        "cpus",
        "depends_on",
        "entrypoint",
        "env_file",
        "group_add",
        "healthcheck",
        "image",
        "init",
        "mem_limit",
        "memswap_limit",
        "networks",
        "pids_limit",
        "ports",
        "read_only",
        "restart",
        "security_opt",
        "stop_grace_period",
        "stop_signal",
        "volumes",
    }
)
CHECK_PROJECT = "dotmac-check"
#: All a container may be given back after dropping every capability.
CAPABILITIES = frozenset(
    {
        "CHOWN",
        "DAC_OVERRIDE",
        "FOWNER",
        "KILL",
        "NET_BIND_SERVICE",
        "SETGID",
        "SETUID",
    }
)
NO_NEW_PRIVILEGES = "no-new-privileges:true"
_NO_NEW_PRIVILEGES = frozenset(
    {"no-new-privileges", "no-new-privileges=true", NO_NEW_PRIVILEGES}
)


def as_bytes(memory: str) -> int:
    """A descriptor's `256m`, `1g`, `2GB` as bytes."""
    number = memory.rstrip("mgbMGB")
    unit = 1024**3 if memory[len(number) :].lower().startswith("g") else 1024**2
    return int(number) * unit


def capabilities(role: Role) -> tuple[str, ...]:
    """What the descriptor asks to add back, from the short list only."""
    if extra := sorted(set(role.security.cap_add) - CAPABILITIES):
        _refuse(f"role {role.code}: capability {', '.join(extra)} is not allowed")
    return tuple(sorted(set(role.security.cap_add)))


def job_limits(role: Role) -> list[str]:
    """The same envelope for a job run from the app's image."""
    return [
        "--security-opt",
        NO_NEW_PRIVILEGES,
        "--cap-drop",
        "ALL",
        *(x for cap in capabilities(role) for x in ("--cap-add", cap)),
        "--memory",
        str(as_bytes(role.resources.memory)),
        "--pids-limit",
        str(role.resources.pids),
        "--cpus",
        role.resources.cpus,
    ]


def _key_folders(role: Role | None, spec: Any) -> set[str]:
    """The only files of this server a container may see: the app's own key
    folders its role declares, under the key root."""
    keys = app_keys_of(spec)
    if role is None or keys is None:
        return set()
    allowed = {
        f"{APP_KEY_ROOT}/{keys.name}/{part}" for part in ("web", "worker", "signing")
    }
    return {
        e.value
        for e in role.security.of_kind("bind_mount")
        if e.mode == "ro" and e.value in allowed
    }


def _envelope(
    name: str, service: Mapping[str, Any], role: Role | None
) -> dict[str, Any]:
    """The limits to run with: the app may tighten, never loosen."""
    of = f"service {name}"
    if not set(service.get("security_opt") or ()) <= _NO_NEW_PRIVILEGES:
        _refuse(f"{of}: security_opt may only say no-new-privileges")
    if "read_only" in service and service["read_only"] is not True:
        _refuse(f"{of}: read_only may only be true")
    ceiling = {
        "mem_limit": as_bytes(role.resources.memory) if role else None,
        "pids_limit": role.resources.pids if role else None,
        "cpus": float(role.resources.cpus) if role else None,
    }
    out: dict[str, Any] = {}
    for key, most in ceiling.items():
        if key not in service:
            if most is not None:
                out[key] = most
            continue
        stated = float(service[key])
        if stated <= 0 or (most is not None and stated > most):
            _refuse(f"{of}: {key} is not a limit within what product.toml allows")
        out[key] = service[key]
    if "mem_limit" not in out:
        _refuse(f"{of}: it has no memory limit (mem_limit)")
    if "memswap_limit" in service:
        swap, memory = int(service["memswap_limit"]), int(out["mem_limit"])
        most = 2 * int(ceiling["mem_limit"] or memory)
        if not memory <= swap <= most:
            _refuse(f"{of}: memswap_limit is not a limit within twice the memory")
        out["memswap_limit"] = service["memswap_limit"]
    out["security_opt"] = [NO_NEW_PRIVILEGES]
    out["cap_drop"] = ["ALL"]
    if role and (added := capabilities(role)):
        out["cap_add"] = list(added)
    return out


def _refuse(what: str) -> None:
    raise PreconditionFailed(
        f"the image's compose file is refused: {what}", code="compose"
    )


def _only(
    found: Mapping[str, Any], allowed: frozenset[str] | set[str], of: str
) -> None:
    if extra := sorted(k for k in found if k not in allowed):
        _refuse(f"{of}: {', '.join(extra)} is not allowed")


def _service(
    name: str,
    service: Mapping[str, Any],
    release: Release,
    *,
    env_file: str,
    port: int,
) -> list[dict[str, Any]]:
    """Refuse or accept one service; returns its volume mounts."""
    of = f"service {name}"
    _only(service, SERVICE_KEYS, of)
    if service.get("image") != release.image:
        _refuse(f"{of}: image is not the ordered one")
    if any(k != "default" or v for k, v in (service.get("networks") or {}).items()):
        _refuse(f"{of}: networks may be the default one only, with no options")
    for entry in service.get("env_file") or ():
        if entry.get("path") != env_file or entry.get("format", "raw") != "raw":
            _refuse(f"{of}: env_file may be ${{DOTMAC_ENV_FILE}} only")
    role = next((r for r in release.spec.roles if r.code == name), None)
    groups = list(role.security.groups) if role else []
    if [str(g) for g in service.get("group_add") or ()] != groups:
        _refuse(f"{of}: its groups are not exactly those product.toml declares")
    keys = _key_folders(role, release.spec)
    bound: set[str] = set()
    mounts = []
    for mount in service.get("volumes") or ():
        if mount.get("type") == "bind":
            _only(
                mount,
                {"type", "source", "target", "read_only", "bind"},
                f"{of} mount",
            )
            source = str(mount.get("source"))
            if (
                source not in keys
                or mount.get("target") != source
                or mount.get("read_only") is not True
            ):
                _refuse(f"{of}: of this server's files only its key folders, to read")
            bound.add(source)
            continue
        _only(mount, {"type", "source", "target", "read_only", "volume"}, f"{of} mount")
        if mount.get("type") != "volume" or mount.get("volume"):
            _refuse(f"{of}: only a declared volume may be mounted, without options")
        mounts.append(
            {
                "type": "volume",
                "source": mount.get("source"),
                "target": mount.get("target"),
                "read_only": bool(mount.get("read_only")),
            }
        )
    mounts.extend(
        {
            "type": "bind",
            "source": folder,
            "target": folder,
            "read_only": True,
            # A missing folder stops the start; docker must not invent one.
            "bind": {"create_host_path": False},
        }
        for folder in sorted(bound)
    )
    declared = {
        (v.name, v.target, v.read_only)
        for role in release.spec.roles
        if role.code == name
        for v in role.volumes
    }
    if bound != keys:
        _refuse(f"{of}: its key folders are not those product.toml declares")
    stored = [m for m in mounts if m["type"] == "volume"]
    if {(m["source"], m["target"], m["read_only"]) for m in stored} != declared:
        _refuse(f"{of}: its volumes are not exactly those product.toml declares")
    ports = service.get("ports") or []
    if name not in release.web_roles:
        if ports:
            _refuse(f"{of}: only the web role publishes a port")
    elif len(ports) != 1 or not (
        set(ports[0]) <= {"mode", "host_ip", "target", "published", "protocol"}
        and ports[0].get("mode", "ingress") == "ingress"
        and ports[0].get("host_ip") == "127.0.0.1"
        and ports[0].get("published") == str(port)
        and ports[0].get("protocol", "tcp") == "tcp"
    ):
        _refuse(f"{of}: it publishes 127.0.0.1:${{DOTMAC_WEB_PORT}} and nothing else")
    return mounts


def contained(
    model: Mapping[str, Any],
    release: Release,
    *,
    env_file: str,
    network: str,
    port: int,
    volumes: Mapping[str, str],
    trial: bool = False,
) -> dict[str, Any]:
    """The file to run, or a refusal.

    `volumes` is this server's name for each declared volume. A trial gets no
    port and, in place of each volume, an empty one that goes with its container.
    """
    _only(
        {k: v for k, v in model.items() if not k.startswith("x-")},
        {"name", "services", "networks", "volumes"},
        "top level",
    )
    networks = model.get("networks") or {}
    _only(networks, {"default"}, "networks")
    default = networks.get("default") or {}
    _only(default, {"name", "external", "ipam"}, "the default network")
    if (
        default.get("name") != network
        or default.get("external") is not True
        or default.get("ipam")
    ):
        _refuse("the default network is ${DOTMAC_NETWORK}, external, and no other")
    for code, entry in (model.get("volumes") or {}).items():
        entry = entry or {}
        _only(entry, {"name"}, f"volume {code}")
        if code not in volumes or entry.get("name") != f"{CHECK_PROJECT}_{code}":
            _refuse(f"volume {code}: it is not declared, or is given a name")
    services = model.get("services") or {}
    roles = {r.code for r in release.spec.roles}
    _only(services, roles | set(release.companions), "services")
    if missing := sorted({*release.web_roles, *release.worker_roles} - set(services)):
        _refuse(f"no service for the role(s) {', '.join(missing)}")
    out: dict[str, Any] = {}
    used: set[str] = set()
    by_code = {r.code: r for r in release.spec.roles}
    for name, service in services.items():
        mounts = _service(name, service, release, env_file=env_file, port=port)
        kept = {k: v for k, v in service.items() if v is not None}
        kept.update(_envelope(name, service, by_code.get(name)))
        kept["env_file"] = [{"path": env_file, "format": "raw", "required": True}]
        kept["networks"] = {"default": None}
        if trial:
            kept.pop("ports", None)
            mounts = [
                {k: v for k, v in m.items() if k != "source"}
                if m["type"] == "volume"
                else m
                for m in mounts
            ]
        used.update(
            m["source"] for m in mounts if m["type"] == "volume" and "source" in m
        )
        if mounts:
            kept["volumes"] = mounts
        out[name] = kept
    return {
        "services": out,
        "networks": {"default": {"name": network, "external": True}},
        "volumes": {c: {"external": True, "name": volumes[c]} for c in sorted(used)},
    }
