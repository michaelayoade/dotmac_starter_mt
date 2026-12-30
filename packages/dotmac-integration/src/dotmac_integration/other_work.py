"""A job of the other application, asked while a person waits.

The asking side of ``dotmac_kernel.other_work``: the limits, the pause after no
answer, and the check of what came back. Nothing of a search is kept here but
who searched, on which connection, the outcome and the count: never the words.
The answering side is :mod:`dotmac_integration.work_search`.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any, Final
from urllib.parse import quote
from uuid import UUID

from dotmac_kernel import other_work
from dotmac_kernel.middleware.rate_limit import (
    AccountAttemptUnavailable,
    shared_over_limit,
)
from dotmac_kernel.page_addresses import checked_address
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve

from dotmac_integration import checks, connections, live, outside
from dotmac_integration.checked_connection import CheckedConnectionError
from dotmac_integration.operations import record_operation

CAPABILITY: Final = "app.work.find.v1"
#: The connection's setting: where people open the other application.
PEOPLE_ADDRESS: Final = "people_address"
#: The Starter address that sends a person on to the record's page.
OPEN_PATH: Final = "/admin/connections/work"
#: After no answer, nobody is asked for this long (each process).
PAUSE_SECONDS: Final = 60.0
AT_ONCE: Final = 4
_slots = threading.BoundedSemaphore(AT_ONCE)
_quiet_until: dict[UUID, float] = {}

#: What is told of a kind's records, least first.
TELLS: Final = ("number", "project", "title")


def _setting(key: str, kind: str, default: Any, label: str, **more: Any) -> Any:
    return SettingSpec(
        domain=SettingDomain("integration"),
        key=f"other_work.{key}",
        value_type=SettingValueType(kind),
        default=default,
        label=label,
        **more,
    )


def _count(key: str, default: int, label: str) -> SettingSpec[int]:
    return _setting(key, "integer", default, label, min_value=1, max_value=100_000)


PERSON_PER_HOUR: Final = _count(
    "per_person_per_hour", 30, "Job searches one person may make in an hour"
)
COMPANY_PER_DAY: Final = _count(
    "per_company_per_day", 2000, "Job searches the company may make in a day"
)
KEY_PER_HOUR: Final = _count(
    "per_key_per_hour", 300, "Searches answered for one key in an hour"
)
CLOSED_DAYS: Final = _count("closed_days", 60, "Closed jobs are still found for (days)")
_PLURAL: Final = {"ticket": "tickets", "task": "tasks", "visit": "visits"}
SHARED: Final = {
    kind: _setting(
        f"{kind}_shared",
        "boolean",
        False,
        f"Let another application find {plural}",
        description="The name a person picks is kept there and read by whoever "
        "reads that record.",
    )
    for kind, plural in _PLURAL.items()
}
_WARNING: Final = {
    "ticket": " Titles are told of every ticket, whoever may see it here.",
    "task": " Titles are told of every task, whoever may see it here.",
    "visit": " Titles are told of every visit, whoever may see it here, and a "
    "visit's title is often a name or an address.",
}
TELLS_OF: Final = {
    kind: _setting(
        f"{kind}_tells",
        "string",
        "number",
        f"What is told of {plural}",
        allowed=set(TELLS),
        description="number, project (number and project) or title." + _WARNING[kind],
    )
    for kind, plural in _PLURAL.items()
}
register_specs(
    [
        PERSON_PER_HOUR,
        COMPANY_PER_DAY,
        KEY_PER_HOUR,
        CLOSED_DAYS,
        *SHARED.values(),
        *TELLS_OF.values(),
    ]
)

_WIDTHS: Final = {"id": 64, "number": 60, "title": 200, "project": 200}


def read_answer(body: bytes) -> tuple[bool, tuple[other_work.Found, ...]] | None:
    """``(more, items)``; None where anything of the answer is not as agreed."""
    try:
        said = json.loads(body)
        more, items = said["more"], said["items"]
        if not isinstance(more, bool) or len(items) > other_work.MOST:
            return None
        found = []
        for item in items:
            values = {name: item[name] for name in _WIDTHS}
            if item["kind"] not in other_work.KINDS or not values["id"]:
                return None
            if any(
                not isinstance(v, str) or len(v) > _WIDTHS[n] or not (v.isprintable())
                for n, v in values.items()
            ):
                return None
            found.append(
                other_work.Found(
                    item["kind"],
                    values["id"],
                    values["number"],
                    values["title"],
                    values["project"],
                )
            )
    except (ValueError, TypeError, KeyError, RecursionError):
        return None
    return more, tuple(found)


def _within(db: Any, tenant_id: UUID, person_id: UUID) -> bool:
    """What can't be counted is not searched."""
    try:
        return not shared_over_limit(
            f"other_work:person:{tenant_id}:{person_id}",
            resolve(db, PERSON_PER_HOUR, tenant_id=tenant_id),
            3600,
        ) and not shared_over_limit(
            f"other_work:company:{tenant_id}",
            resolve(db, COMPANY_PER_DAY, tenant_id=tenant_id),
            86400,
        )
    except AccountAttemptUnavailable:
        return False


class Asking:
    """``dotmac_kernel.other_work.Port``."""

    def connection(self, db: Any, tenant_id: UUID) -> UUID | None:
        serving = checks._serving(db, tenant_id, CAPABILITY)
        return None if serving is None else serving[0].id

    def ask(
        self, db: Any, tenant_id: UUID, person_id: UUID, words: str
    ) -> other_work.Asked:
        serving = checks._serving(db, tenant_id, CAPABILITY)
        if serving is None:
            return other_work.Asked("unreachable")
        connection_id, binding_id = serving[0].id, serving[1].id
        if not _within(db, tenant_id, person_id):
            return other_work.Asked("limit", connection_id)
        if _quiet_until.get(connection_id, 0.0) > time.monotonic():
            return other_work.Asked("unreachable", connection_id)
        try:
            client = live.live_client(db, tenant_id, CAPABILITY).client
        except live.NotConnected:
            return other_work.Asked("unreachable", connection_id)
        if not _slots.acquire(blocking=False):
            return other_work.Asked("busy", connection_id)
        try:
            # nothing is waiting to be saved on this road: the database
            # connection is given back while the other application is asked
            if not (db.new or db.dirty or db.deleted or db.in_nested_transaction()):
                db.commit()
            try:
                response = client.ask(words)
            except CheckedConnectionError:
                response = None
        finally:
            _slots.release()
        state, items = self._answered(
            db, tenant_id, connection_id, binding_id, response
        )
        record_operation(
            db,
            action="other_work.searched",
            entity_type="other_work",
            entity_id=str(connection_id),
            details={"actor": str(person_id), "outcome": state, "count": len(items)},
            tenant_id=tenant_id,
        )
        return other_work.Asked(state, connection_id, items)

    def _answered(
        self,
        db: Any,
        tenant_id: UUID,
        connection_id: UUID,
        binding_id: UUID,
        response: Any,
    ) -> tuple[str, tuple[other_work.Found, ...]]:
        read = (
            read_answer(response.body)
            if response is not None and response.status == 200
            else None
        )
        if read is not None:
            more, items = read
            return ("more", ()) if more else ("answered", items)
        if response is not None and response.status in (401, 403):
            # a key that stopped working shows on the connection's page
            outside.note(
                db,
                tenant_id=tenant_id,
                binding_id=binding_id,
                kind="call",
                code="access_refused",
            )
        else:
            _quiet_until[connection_id] = time.monotonic() + PAUSE_SECONDS
        return "unreachable", ()

    def address(
        self, db: Any, tenant_id: UUID, connection_id: UUID, kind: str, other_id: str
    ) -> str:
        connected = checks._serving(db, tenant_id, CAPABILITY, str(connection_id))
        if connected is None or kind not in other_work.KINDS:
            return ""
        revision = connections.current_revision(db, connected[0])
        config = {} if revision is None else dict(revision.config_json or {})
        front = checked_address(config.get(PEOPLE_ADDRESS))
        if not front:
            return ""
        return f"{front}{OPEN_PATH}/{kind}/{quote(other_id, safe='')}"


other_work.bind_other_work(Asking())

__all__ = [
    "CAPABILITY",
    "CLOSED_DAYS",
    "COMPANY_PER_DAY",
    "KEY_PER_HOUR",
    "OPEN_PATH",
    "PERSON_PER_HOUR",
    "SHARED",
    "TELLS",
    "TELLS_OF",
    "Asking",
    "read_answer",
]
