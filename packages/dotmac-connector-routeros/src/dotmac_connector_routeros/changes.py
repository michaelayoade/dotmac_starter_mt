"""The fixed changes. Each states what it expects, reads back, and is sent once.

A row is found only by its owner mark (``<mark>:<key>``), so a row somebody made
by hand is never changed or removed. A session is ended by its session number,
never by login, so a repeat cannot cut the session that replaced it.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Final

from dotmac_integration.spi import ProvisioningResult
from dotmac_integration.spi import ProvisionResultStatus as Status

from dotmac_connector_routeros.errors import Lost, NotSent, Rejected, RouterError
from dotmac_connector_routeros.resources import (
    BGP_INSTANCE_SINCE,
    RESOURCES,
    differing,
    is_secret_field,
    text_of,
)
from dotmac_connector_routeros.wire import Row, Wire

SESSION_PATH: Final = "/ppp/active"
NOT_CHECKABLE: Final = "accepted_value_not_checkable"
_KEY: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,90}$")
_STOPS: Final = frozenset({"drop", "reject", "tarpit"})
_ROW_ID: Final = re.compile(r"^\*[0-9A-F]{1,8}$")


class Refused(Exception):
    """Ends a change with a status and a stable code."""

    def __init__(self, status: Status, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


def _invalid() -> Refused:
    return Refused(Status.TERMINAL, "invalid_step")


def result(
    status: Status, code: str | None = None, ref: str | None = None, **evidence: object
) -> ProvisioningResult:
    return ProvisioningResult(
        status=status,
        error_code=code,
        provider_operation_ref=ref,
        evidence=evidence,
    )


def resource_name(value: object) -> str:
    if not isinstance(value, str) or value not in RESOURCES:
        raise _invalid()
    return value


def row_key(value: object) -> str:
    if not isinstance(value, str) or not _KEY.fullmatch(value):
        raise _invalid()
    return value


def field_values(
    resource: str, value: object, secrets: Mapping[str, object], *, whole: bool
) -> dict[str, str]:
    """Wished (``whole``) or expected fields as text, secrets resolved."""
    kind = RESOURCES[resource]
    if not isinstance(value, Mapping) or not value or set(value) - kind.fields:
        raise _invalid()
    if whole and kind.required - set(value):
        raise _invalid()
    out: dict[str, str] = {}
    for field, item in value.items():
        if field in kind.secrets or is_secret_field(field):
            if not isinstance(item, Mapping) or set(item) != {"secret_ref"}:
                raise _invalid()
            held = secrets.get(str(item["secret_ref"]))
            if not isinstance(held, str) or not held:
                raise Refused(Status.TERMINAL, "secret_missing")
            out[field] = held
        elif isinstance(item, str | int | bool):
            out[field] = text_of(item)
        else:
            raise _invalid()
    return out


def fits_version(wire: Wire, resource: str, wished: Mapping[str, str]) -> None:
    """A BGP connection is written as this router's version names our AS."""
    if resource != "bgp_connection":
        return
    rows = wire.rows("/system/resource")
    found = re.match(r"(\d+)\.(\d+)", rows[0].get("version", "") if rows else "")
    if found is None or int(found[1]) != 7:
        raise Refused(Status.TERMINAL, "router_version_unsupported")
    instanced = (7, int(found[2])) >= BGP_INSTANCE_SINCE
    if instanced and "instance" not in wished:
        raise Refused(Status.TERMINAL, "bgp_instance_required")
    if not instanced and "instance" in wished:
        raise Refused(Status.TERMINAL, "bgp_instance_unsupported")


def marked(wire: Wire, resource: str, mark: str) -> list[Row]:
    return wire.rows(RESOURCES[resource].path, {"comment": mark})


@dataclass(frozen=True, slots=True)
class Session:
    """A connected, proven router, and a way to reach it again."""

    wire: Wire
    again: Callable[[], Wire]


class Change:
    """``holds`` reads the wished state; ``guard`` and ``send`` make it so."""

    #: Set when the router was read and does not show a secret we gave it.
    unreadable = False
    #: Said with a success; and whether a write was attempted.
    done_code: str | None = None
    sent = False

    def holds(self, wire: Wire) -> str | None:
        """The reference of the wished state when the router shows it."""
        raise NotImplementedError

    def guard(self, wire: Wire) -> None:
        raise NotImplementedError

    def send(self, wire: Wire) -> None:
        raise NotImplementedError

    def apply(self, session: Session) -> ProvisioningResult:
        wire = session.wire
        found = self.holds(wire)
        if found is not None and not self.unreadable:
            return result(Status.SUCCEEDED, self.done_code, found)  # nothing to send
        self.guard(wire)
        refused = sent = False
        self.sent = True
        try:
            self.send(wire)
            sent = True
        except Rejected:
            refused = True
        except NotSent as exc:
            return result(Status.RETRYABLE, exc.code)
        except Lost:
            pass  # it may be on the router: only reading tells
        try:
            if refused:
                found = self.holds(wire)
            else:
                fresh = session.again()
                try:
                    found = self.holds(fresh)
                finally:
                    fresh.close()
        except (RouterError, Refused):
            return result(Status.AMBIGUOUS, "outcome_unknown")
        if refused and (found is None or self.unreadable):
            return result(Status.TERMINAL, "router_refused")
        if found is not None and self.unreadable:
            if sent:  # the router answered the write; a lost one proves nothing
                return result(Status.SUCCEEDED, NOT_CHECKABLE, found)
            return result(Status.AMBIGUOUS, "outcome_unknown")
        if found is not None:
            return result(Status.SUCCEEDED, self.done_code, found)
        return result(Status.AMBIGUOUS, "read_back_differs")


class _RowChange(Change):
    def __init__(
        self,
        body: Mapping[str, object],
        secrets: Mapping[str, object],
        mark: Callable[[str], str],
        block_lists: tuple[str, ...],
        *,
        present: bool,
    ) -> None:
        wanted = {"resource", "key", "expect"} | ({"values"} if present else set())
        if set(body) != wanted:
            raise _invalid()
        self.resource = resource_name(body["resource"])
        self.mark = mark(row_key(body["key"]))
        self.wished = (
            field_values(self.resource, body["values"], secrets, whole=True)
            if present
            else None
        )
        expect = body["expect"]
        self.expect = (
            None
            if expect == "absent"
            else field_values(self.resource, expect, secrets, whole=False)
        )
        self.block_lists = block_lists
        for fields in (self.wished, self.expect):
            self._not_a_block(fields or {})
        if self.wished is not None:
            _conditioned(self.resource, self.wished)

    def _not_a_block(self, fields: Mapping[str, str]) -> None:
        """Entries of the caller's block lists are changed by block orders."""
        if (
            self.resource == "firewall_address_list"
            and fields.get("list") in self.block_lists
        ):
            raise Refused(Status.TERMINAL, "use_block_operation")

    def _rows(self, wire: Wire) -> list[Row]:
        rows = marked(wire, self.resource, self.mark)
        for row in rows:
            self._not_a_block(row)
        return rows

    def _differing(self, row: Row, wished: Mapping[str, str]) -> list[str]:
        """A secret the router does not show cannot be compared."""
        hidden = RESOURCES[self.resource].secrets - set(row)
        return [f for f in differing(self.resource, row, wished) if f not in hidden]

    def _expected(self, rows: list[Row]) -> list[Row]:
        if self.expect is None:
            return []
        return [r for r in rows if not self._differing(r, self.expect)]

    def holds(self, wire: Wire) -> str | None:
        rows = self._rows(wire)
        self.unreadable = False
        if self.wished is None:
            if not rows:
                return self.mark
            if self.sent and not self._expected(rows):
                self.done_code = "others_with_mark_remain"
                return self.mark
            return None
        if len(rows) == 1 and not self._differing(rows[0], self.wished):
            secrets = RESOURCES[self.resource].secrets & set(self.wished)
            self.unreadable = bool(secrets - set(rows[0]))
            return rows[0].get(".id", self.mark)
        return None

    def _copies(self, rows: list[Row]) -> bool:
        """Several rows with our mark that all say what is wished."""
        assert self.wished is not None
        wished = self.wished
        return len(rows) > 1 and not any(self._differing(r, wished) for r in rows)

    def guard(self, wire: Wire) -> None:
        rows = self._rows(wire)
        if self.wished is None:
            if not self._expected(rows):
                raise Refused(Status.TERMINAL, "state_differs")
            return
        if len(rows) > 1:
            if not self._copies(rows):
                raise Refused(Status.TERMINAL, "duplicate_mark")
            return
        if self.expect is None:
            if rows:
                raise Refused(Status.TERMINAL, "state_differs")
        elif not rows or self._differing(rows[0], self.expect):
            raise Refused(Status.TERMINAL, "state_differs")
        fits_version(wire, self.resource, self.wished)

    def send(self, wire: Wire) -> None:
        path = RESOURCES[self.resource].path
        rows = self._rows(wire)
        if self.wished is None:
            for row in self._expected(rows):
                wire.remove(path, row[".id"])
        elif self._copies(rows):
            self.done_code = "duplicates_removed"
            for row in rows[1:]:
                wire.remove(path, row[".id"])
        elif rows:
            # A secret the router does not show is always given again.
            changed = differing(self.resource, rows[0], self.wished)
            wire.set(path, rows[0][".id"], {f: self.wished[f] for f in changed})
        else:
            wire.add(path, {**self.wished, "comment": self.mark})


_UPTIME: Final = re.compile(
    r"^(?:(\d+)w)?(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m(?!s))?(?:(\d+)s)?(?:\d+ms)?$"
)


_OFFSET: Final = re.compile(r"^([+-])(\d\d):(\d\d)$")


def router_now(wire: Wire) -> int | None:
    """The router's own clock in seconds since the epoch, or ``None`` when it
    cannot be read. The worker's clock never takes part."""
    try:
        rows = wire.rows("/system/clock")
    except Rejected:
        return None
    row = rows[0] if rows else {}
    offset = _OFFSET.match(row.get("gmt-offset", ""))
    if offset is None:
        return None
    zone = timedelta(hours=int(offset[2]), minutes=int(offset[3]))
    written = f"{row.get('date', '')} {row.get('time', '')}"
    for shape in ("%Y-%m-%d %H:%M:%S", "%b/%d/%Y %H:%M:%S"):
        try:
            local = datetime.strptime(written, shape)
            here = timezone(-zone if offset[1] == "-" else zone)
            return int(local.replace(tzinfo=here).timestamp())
        except ValueError:
            continue
    return None


def started_at(row: Mapping[str, str], now: int | None) -> int | None:
    """When a session began: the router's time now less the session's uptime."""
    found = _UPTIME.match(row.get("uptime", ""))
    if now is None or found is None or not row.get("uptime"):
        return None
    weeks, days, hours, minutes, seconds = (int(part or 0) for part in found.groups())
    up = (((weeks * 7 + days) * 24 + hours) * 60 + minutes) * 60 + seconds
    return now - up


class _EndSession(Change):
    """``{"session", "expect": {"name", "session_id", "started"}}`` as the
    session read gave them. "Gone" is said only when the router shows nothing
    of that session; a partial match is unknown, and nothing is ended."""

    def __init__(self, body: Mapping[str, object], tolerance: int) -> None:
        expect = body.get("expect")
        session = body.get("session")
        if (
            set(body) != {"session", "expect"}
            or not isinstance(session, str)
            or not _ROW_ID.fullmatch(session)
            or not isinstance(expect, Mapping)
            or set(expect) != {"name", "session_id", "started"}
            or not isinstance(expect["name"], str)
            or not isinstance(expect["session_id"], str)
            or type(expect["started"]) is not int
        ):
            raise _invalid()
        self.session = session
        self.name = expect["name"]
        self.session_id = expect["session_id"]
        self.started = expect["started"]
        self.tolerance = tolerance

    def _there(self, wire: Wire) -> bool:
        doubt = False
        for row in wire.rows(SESSION_PATH):
            numbered = row.get(".id") == self.session
            same = row.get("session-id") == self.session_id
            if numbered and same and row.get("name") == self.name:
                began = started_at(row, router_now(wire))
                if began is not None and abs(began - self.started) <= self.tolerance:
                    return True
                doubt = True
            elif same or (numbered and not row.get("session-id")):
                doubt = True
        if doubt:
            raise Refused(Status.AMBIGUOUS, "session_unknown")
        return False

    def holds(self, wire: Wire) -> str | None:
        if self._there(wire):
            return None
        self.done_code = None if self.sent else "session_already_gone"
        return self.session

    def guard(self, wire: Wire) -> None:
        pass  # `holds` compared the session right before this

    def send(self, wire: Wire) -> None:
        wire.remove(SESSION_PATH, self.session)


ROW_OPERATIONS: Final = ("row.ensure", "row.remove")
SESSION_OPERATIONS: Final = ("session.end",)


def build(
    operation: str,
    body: Mapping[str, object],
    secrets: Mapping[str, object],
    mark: Callable[[str], str],
    *,
    block_lists: tuple[str, ...] = (),
    session_tolerance: int = 30,
) -> Change:
    if operation == "session.end":
        return _EndSession(body, session_tolerance)
    present = operation == "row.ensure"
    return _RowChange(body, secrets, mark, block_lists, present=present)


_locks: dict[str, threading.Lock] = {}
_guard = threading.Lock()


@contextmanager
def one_change(router: str, wait: float = 0.0) -> Iterator[None]:
    """Changes to one router run one after the other in this process. Across
    processes it is the engine's job: one concurrency key per router."""
    with _guard:
        lock = _locks.setdefault(router, threading.Lock())
    if not (lock.acquire(timeout=wait) if wait else lock.acquire(blocking=False)):
        raise Refused(Status.RETRYABLE, "router_busy")
    try:
        yield
    finally:
        lock.release()


def _conditioned(resource: str, wished: Mapping[str, str]) -> None:
    """A rule that drops must say what: without it everything stops."""
    if resource != "firewall_filter" or wished.get("action") not in _STOPS:
        return
    if not set(wished) - {"chain", "action", "disabled", "log", "log-prefix"}:
        raise Refused(Status.TERMINAL, "rule_without_condition")


__all__ = [
    "Change",
    "NOT_CHECKABLE",
    "ROW_OPERATIONS",
    "Refused",
    "SESSION_OPERATIONS",
    "SESSION_PATH",
    "Session",
    "router_now",
    "started_at",
    "build",
    "field_values",
    "marked",
    "one_change",
    "resource_name",
    "result",
    "row_key",
]
