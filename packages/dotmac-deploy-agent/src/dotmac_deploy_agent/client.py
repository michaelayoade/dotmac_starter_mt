"""The three calls to the control plane: enrol, poll, report."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

from . import __version__
from .journal import Journal
from .keys import ServerKey, b64
from .refusal import Refusal
from .transport import Transport

ENROL = "/agent/v1/enrol"
POLL = "/agent/v1/poll"
REPORTS = {"step": "/agent/v1/reports/step", "finish": "/agent/v1/reports/finish"}
#: The control plane will never take these; anything else is tried again.
PERMANENT = (400, 404, 409, 413, 422)


class Client:
    def __init__(
        self,
        transport: Transport,
        key: ServerKey,
        server_id: str,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.transport, self.key, self.server_id = transport, key, server_id
        self.clock = clock

    def _post(self, path: str, document: dict[str, Any]) -> tuple[int, bytes]:
        body = json.dumps(document, sort_keys=True).encode()
        headers = {
            "Content-Type": "application/json",
            **self.key.headers(self.server_id, "POST", path, int(self.clock()), body),
        }
        return self.transport.post(path, headers, body)

    def contact(self, report: dict[str, Any]) -> list[object]:
        """Send the contact report; the answer is the orders that wait."""
        status, body = self._post(POLL, report)
        try:
            orders = json.loads(body)["orders"] if status == 200 else None
        except (ValueError, KeyError, TypeError):
            orders = None
        if not isinstance(orders, list):
            raise Refusal("cp_response")
        return orders

    def flush(self, journal: Journal) -> None:
        """Oldest first. Stops at the first that may succeed later."""
        for path in journal.pending():
            report = json.loads(path.read_bytes())
            status, _ = self._post(REPORTS[report["kind"]], report["body"])
            if 200 <= status < 300:
                journal.drop(path)
            elif status in PERMANENT:
                journal.set_aside(path)
            else:
                raise Refusal("cp_refused")


def enrol(transport: Transport, key: ServerKey, code: str) -> tuple[str, list[str]]:
    """Present the one-time code; get this server's id and the order keys."""
    body = json.dumps(
        {"code": code, "public_key": b64(key.public), "agent_version": __version__}
    ).encode()
    status, reply = transport.post(ENROL, {"Content-Type": "application/json"}, body)
    try:
        data = json.loads(reply) if status == 200 else {}
        server_id, order_keys = data["server_id"], data["order_keys"]
        if not isinstance(server_id, str) or not isinstance(order_keys, list):
            raise ValueError
        if not order_keys or not all(isinstance(k, str) for k in order_keys):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise Refusal("enrol_refused") from None
    return server_id, order_keys
