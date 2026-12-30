"""The server's own file, `server.toml`: root-owned, never written by an order.

One file for the agent and the deploy engine. The engine reads `state_dir`,
`docker`, `[signer]` and `[environments]`; the agent adds `[agent]`, which holds
the control plane's order keys. Only `dotmac-server`, run as root, writes it.
"""

from __future__ import annotations

import base64
import json
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .files import require_owned, write_private
from .order import ENVIRONMENT
from .refusal import Refusal
from .run import PROCESS, SYSTEMD, default_mode

DEFAULT_PATH = Path("/etc/dotmac-deploy/server.toml")


@dataclass(frozen=True)
class ServerFile:
    path: Path
    state_dir: Path
    docker: str
    signer: Mapping[str, Any]
    environments: Mapping[str, Path]
    cp_url: str
    ca_file: str
    server_id: str
    order_keys: tuple[bytes, ...]
    engine: tuple[str, ...]
    poll_seconds: int
    #: How the engine is run apart from the agent.
    runner: str

    @property
    def agent_dir(self) -> Path:
        return self.state_dir / "agent"


def decode_key(text: str) -> bytes:
    try:
        raw = base64.b64decode(text, validate=True)
    except ValueError:
        raise Refusal("order_key_invalid") from None
    if len(raw) != 32:
        raise Refusal("order_key_invalid")
    return raw


def read_table(path: Path, owner_uid: int) -> dict[str, Any]:
    require_owned(path.parent, owner_uid)
    require_owned(path, owner_uid)
    try:
        return tomllib.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        raise Refusal("server_file_invalid") from None


def load(path: Path, *, owner_uid: int = 0) -> ServerFile:
    data = read_table(path, owner_uid)
    try:
        agent = data.get("agent", {})
        environments = {
            str(name): Path(folder)
            for name, folder in data.get("environments", {}).items()
        }
        if any(not ENVIRONMENT.match(name) for name in environments):
            raise ValueError("environment name")
        engine = tuple(str(part) for part in agent.get("engine", ["dotmac-deploy"]))
        cp_url = str(agent.get("cp_url", ""))
        runner = str(agent.get("runner", default_mode()))
        if runner not in (SYSTEMD, PROCESS):
            raise ValueError("runner")
        if not engine or (cp_url and not cp_url.startswith("https://")):
            raise ValueError("agent")
        return ServerFile(
            path=path,
            state_dir=Path(data["state_dir"]),
            docker=str(data["docker"]),
            signer=dict(data["signer"]),
            environments=environments,
            cp_url=cp_url.rstrip("/"),
            ca_file=str(agent.get("ca_file", "")),
            server_id=str(agent.get("server_id", "")),
            order_keys=tuple(decode_key(k) for k in agent.get("order_keys", [])),
            engine=engine,
            poll_seconds=max(1, int(agent.get("poll_seconds", 15))),
            runner=runner,
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        raise Refusal("server_file_invalid") from None


def _value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_value(v) for v in value) + "]"
    if isinstance(value, str):
        return json.dumps(value)  # a JSON string is a TOML basic string
    raise Refusal("server_file_invalid")


def save(path: Path, data: Mapping[str, Any]) -> None:
    """Rewrite the file: plain values first, then one level of tables."""
    lines = [
        f"{json.dumps(k)} = {_value(v)}"
        for k, v in data.items()
        if not isinstance(v, dict)
    ]
    for name, table in data.items():
        if isinstance(table, dict):
            lines.append(f"\n[{name}]")
            lines.extend(f"{json.dumps(k)} = {_value(v)}" for k, v in table.items())
    text = "\n".join(lines) + "\n"
    if tomllib.loads(text) != dict(data):
        raise Refusal("server_file_invalid")
    write_private(path, text.encode(), 0o600)
