"""What the agent has accepted, what runs, and what it still owes the control
plane.

The order number is written before an order is acted on, so a crash can lose an
order but never run it twice. Numbers are counted per order key. The last
accepted orders are remembered, so one delivered again gets its answer again.
Reports wait in `outbox/` until acknowledged.
"""

from __future__ import annotations

import fcntl
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from .files import private_dir, read_json, write_json
from .refusal import Refusal

#: Accepted orders remembered.
REMEMBERED = 100


class Journal:
    def __init__(self, folder: Path) -> None:
        self.folder = private_dir(folder)
        self.outbox = private_dir(folder / "outbox")
        self._state = folder / "journal.json"

    def read(self) -> dict[str, Any]:
        state = read_json(self._state)
        if state is None:
            return {
                "high_water": {},
                "accepted": {},
                "inflight": {},
                "agent_order": None,
            }
        if not isinstance(state, dict) or not isinstance(state.get("high_water"), dict):
            raise Refusal("state_unreadable")
        return state

    @contextmanager
    def _edit(self) -> Iterator[dict[str, Any]]:
        """`dotmac-server` writes here too."""
        fd = os.open(self.folder / "journal.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            state = self.read()
            yield state
            write_json(self._state, state)
        finally:
            os.close(fd)

    # ── orders ──
    def accept(self, key: str, number: int, digest: str) -> None:
        with self._edit() as state:
            if number <= state["high_water"].get(key, 0):
                raise Refusal("number_already_used")
            state["high_water"][key] = number
            accepted = state["accepted"]
            accepted[f"{key}:{number}"] = {"digest": digest, "number": number}
            for old in sorted(accepted, key=lambda k: accepted[k]["number"])[
                :-REMEMBERED
            ]:
                del accepted[old]

    def accepted(self, key: str, number: int) -> dict[str, Any] | None:
        found = self.read()["accepted"].get(f"{key}:{number}")
        return None if found is None else dict(found)

    def remember(self, number: int, kind: str, body: dict[str, Any]) -> None:
        with self._edit() as state:
            for entry in state["accepted"].values():
                if entry["number"] == number:
                    entry[kind] = body

    def forget(self, key: str) -> None:
        """The count for one order key starts again."""
        with self._edit() as state:
            state["high_water"].pop(key, None)
            for name in [n for n in state["accepted"] if n.startswith(f"{key}:")]:
                del state["accepted"][name]

    # ── what runs ──
    def inflight(self) -> dict[str, dict[str, Any]]:
        return dict(self.read()["inflight"])

    def begin(self, env: str, item: dict[str, Any]) -> None:
        with self._edit() as state:
            state["inflight"][env] = item

    def patch(self, env: str, **changes: Any) -> None:
        with self._edit() as state:
            if env in state["inflight"]:
                state["inflight"][env].update(changes)

    def end(self, env: str) -> None:
        with self._edit() as state:
            state["inflight"].pop(env, None)

    def agent_order(self, number: int | None) -> None:
        with self._edit() as state:
            state["agent_order"] = number

    # ── deploys that wait for a person to confirm them ──
    def confirms(self) -> dict[str, dict[str, Any]]:
        return dict(self.read().get("confirms", {}))

    def await_confirm(self, env: str, item: dict[str, Any]) -> None:
        with self._edit() as state:
            state.setdefault("confirms", {})[env] = item

    def settled(self, env: str) -> None:
        with self._edit() as state:
            state.get("confirms", {}).pop(env, None)

    # ── orders held back while another app's run is alive ──
    def waiting(self) -> dict[str, dict[str, Any]]:
        return dict(self.read().get("waiting", {}))

    def wait_for(self, env: str, request: dict[str, Any]) -> None:
        with self._edit() as state:
            state.setdefault("waiting", {})[env] = request

    def stop_waiting(self, env: str) -> None:
        with self._edit() as state:
            state.get("waiting", {}).pop(env, None)

    # ── reports ──
    def queue(self, kind: str, body: dict[str, Any]) -> None:
        name = f"{time.time_ns():020d}-{os.getpid()}.json"
        write_json(self.outbox / name, {"kind": kind, "body": body})

    def queue_once(self, kind: str, body: dict[str, Any]) -> None:
        """For answers to refused orders, which may be delivered many times."""
        report = {"kind": kind, "body": body}
        if not any(read_json(path) == report for path in self.pending()):
            self.queue(kind, body)

    def pending(self) -> list[Path]:
        return sorted(p for p in self.outbox.glob("*.json"))

    def set_aside(self, path: Path) -> None:
        """A report the control plane refuses for good is kept, not retried."""
        os.replace(path, private_dir(self.folder / "rejected") / path.name)

    def drop(self, path: Path) -> None:
        with suppress(FileNotFoundError):
            path.unlink()

    @contextmanager
    def only_one(self) -> Iterator[None]:
        fd = os.open(self.folder / "agent.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Refusal("agent_already_running") from None
            yield
        finally:
            os.close(fd)
