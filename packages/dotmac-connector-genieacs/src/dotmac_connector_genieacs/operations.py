"""The fixed reads and changes. There is no "send any task".

## The results of a change

| meaning | status | when |
|---|---|---|
| Done | ``SUCCEEDED`` | the device confirmed it, read from the device just now |
| Accepted, value not checkable | ``SUCCEEDED`` with code | a password the device took |
| Refused | ``TERMINAL`` | the device or a check said no; no task of ours remains |
| Not sent | ``RETRYABLE`` | busy, no answer, no login; nothing remains queued |
| Waiting | ``PENDING`` | accepted; the device will fetch it |
| Unknown | ``AMBIGUOUS`` or ``NOT_FOUND`` | it may have happened; only reading tells |

A fault is a refusal only when its code came from the device (``cwmp.9xxx``). A
dropped link, a timeout or an unknown code is unknown: the task and its fault
are removed so that the server does not send it again, and ``observe`` reads.
``RETRYABLE`` from ``apply`` makes the engine send again, so it is returned only
when no task of ours can run any more.

The server's stored copy is never a confirmation: ``SUCCEEDED`` needs a read
that the device answered for this operation.

Evidence carries counts, codes and read times only: never a value, a serial
number or an address.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from dotmac_integration.spi import ProvisioningResult, ProvisionResultStatus

from dotmac_connector_genieacs.client import AcsClient, AcsError, NotSent, Rejected
from dotmac_connector_genieacs.scripts import (
    IDENTITY_FIELDS,
    NAME_RE,
    PATH_RE,
    Automation,
    SettingsInvalid,
    is_generated,
    preset_matches,
    render,
    typed_value,
)

logger = logging.getLogger("dotmac_connector_genieacs")

Status = ProvisionResultStatus
_MARKERS: Final = {"reboot": "_lastBoot", "factoryReset": "_lastBootstrap"}
#: Life of a task that must not wait for a device that is away.
NEVER_QUEUE_SECONDS: Final = 30
#: The longest gap between two observations of a firmware order.
MAX_OBSERVE_SECONDS: Final = 60
#: The server's retry wait must be this many times the observation gap.
_OBSERVE_MARGIN: Final = 5
#: The number given for a change whose task number never came back.
LOST: Final = "lost"
FIRMWARE_TYPE: Final = "1 Firmware Upgrade Image"
NOT_CHECKABLE: Final = "accepted_value_not_checkable"
_BOOLEAN: Final = "xsd:boolean"
_READ_TURNS: Final = 3
_READ_PAUSE: Final = 0.5
_REPAIR_TURNS: Final = 6
_REPAIR_PAUSE: Final = 3.0
_CHANGE_TASKS: Final = frozenset(
    {
        "setParameterValues",
        "addObject",
        "deleteObject",
        "reboot",
        "factoryReset",
        "download",
    }
)


class Refused(Exception):
    """Ends a change with a status and a stable code."""

    def __init__(self, status: ProvisionResultStatus, code: str) -> None:
        self.status = status
        self.code = code
        super().__init__(code)


def result(
    status: ProvisionResultStatus,
    code: str | None = None,
    ref: str | None = None,
    **evidence: object,
) -> ProvisioningResult:
    return ProvisioningResult(
        status=status,
        error_code=code,
        provider_operation_ref=ref,
        evidence=evidence,
    )


# -- input ---------------------------------------------------------------------


def _invalid() -> Refused:
    return Refused(Status.TERMINAL, "invalid_step")


def _exact(step: Mapping[str, object], *required: str) -> None:
    if set(step) != set(required):
        raise _invalid()


def device_ref(value: object) -> str:
    """One device's name. The server reads ``*`` and ``/.../`` as patterns."""
    if (
        not isinstance(value, str)
        or not 0 < len(value) <= 256
        or not value.isprintable()
        or "*" in value
        or value.startswith("/")
    ):
        raise _invalid()
    return value


def path_of(value: object) -> str:
    if not isinstance(value, str) or not PATH_RE.fullmatch(value):
        raise _invalid()
    return value


def _mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or not all(isinstance(k, str) for k in value):
        raise _invalid()
    return value


def _int_list(value: object) -> frozenset[int]:
    if not isinstance(value, list | tuple) or not all(type(i) is int for i in value):
        raise _invalid()
    return frozenset(value)


# -- reading a device document -------------------------------------------------


def node(document: Mapping[str, Any], path: str) -> Mapping[str, Any] | None:
    current: Any = document
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return None
        current = current[part]
    return current if isinstance(current, Mapping) else None


def value_of(document: Mapping[str, Any], path: str) -> object:
    found = node(document, path)
    return None if found is None else found.get("_value")


def instances_of(document: Mapping[str, Any], path: str) -> frozenset[int]:
    found = node(document, path) or {}
    return frozenset(int(k) for k in found if k.isdigit())


def same(found: object, wished: object, kind: object = None) -> bool:
    """``1``, ``"1"`` and ``True`` are one value for a boolean only."""

    def text(value: object) -> str:
        if isinstance(value, bool):
            return "1" if value else "0"
        if kind == _BOOLEAN and str(value).lower() in ("true", "false"):
            return "1" if str(value).lower() == "true" else "0"
        return str(value)

    if found is None or wished is None:
        return found is wished
    return text(found) == text(wished)


def matches(
    document_: Mapping[str, Any], path: str, wished: object, kind: object = None
) -> bool:
    entry = node(document_, path) or {}
    return same(entry.get("_value"), wished, kind or entry.get("_type"))


# -- tasks and faults ------------------------------------------------------------


def expired(task: Mapping[str, Any], now: datetime | None = None) -> bool:
    """The server keeps an expired task until the device next connects."""
    expiry = task.get("expiry")
    if not isinstance(expiry, str):
        return False
    try:
        return datetime.fromisoformat(expiry) <= (now or datetime.now(UTC))
    except (ValueError, TypeError):
        return False


def waiting(client: AcsClient, device: str) -> list[dict[str, Any]]:
    """Queued changes that can still run. Expired ones are removed; queued reads
    do not make a device busy."""
    live = []
    for task in client.tasks(device):
        if task.get("name") not in _CHANGE_TASKS:
            continue
        if expired(task, client.server_time):
            withdraw(client, device, str(task.get("_id")))
        else:
            live.append(task)
    return live


def same_task(queued: Mapping[str, Any], task: Mapping[str, object]) -> bool:
    name = task.get("name")
    if queued.get("name") != name:
        return False
    if name == "setParameterValues":
        return sorted(map(list, queued.get("parameterValues") or [])) == sorted(
            map(list, task.get("parameterValues") or [])  # type: ignore[call-overload]
        )
    return all(queued.get(key) == value for key, value in task.items())


def admit(
    client: AcsClient, device: str, task: Mapping[str, object]
) -> ProvisioningResult | None:
    """A repeated order finds its own task; anything else waiting means busy."""
    queued = waiting(client, device)
    for item in queued:
        if same_task(item, task):
            ref = stamped(str(item.get("_id")), str(item.get("timestamp", "")))
            return result(Status.PENDING, ref=ref, waiting=True)
    if queued:
        raise Refused(Status.RETRYABLE, "device_busy")
    return None


def task_fault(
    client: AcsClient, device: str, task_id: str
) -> Mapping[str, Any] | None:
    wanted = f"{device}:task_{task_id}"
    return next((f for f in client.faults(device) if f.get("_id") == wanted), None)


def withdraw(client: AcsClient, device: str, task_id: str) -> str:
    """Remove a task and its fault, so the server does not send it again.

    ``removed``: this call took the task off the queue. ``absent``: it was
    already gone. ``kept``: it may still run.
    """
    outcome = "removed"
    try:
        try:
            client.delete_task(task_id)
        except Rejected as exc:
            if exc.code != "not_found":
                return "kept"
            outcome = "absent"
        with suppress(Rejected):
            client.delete_fault(f"{device}:task_{task_id}")
        if any(t.get("_id") == task_id for t in client.tasks(device)):
            return "kept"
        if task_fault(client, device, task_id) is not None:
            return "kept"
    except AcsError:
        return "kept"
    return outcome


def failed(
    client: AcsClient, device: str, task_id: str, fault: Mapping[str, Any]
) -> ProvisioningResult:
    """What a fault means. Only the device's own fault code is a refusal."""
    gone = withdraw(client, device, task_id) != "kept"
    if not gone:
        return result(Status.AMBIGUOUS, "task_not_withdrawn", task_id)
    if str(fault.get("code", "")).startswith("cwmp.9"):
        return result(Status.TERMINAL, "device_fault", task_id)
    return result(Status.AMBIGUOUS, "link_lost", task_id)


def ask(client: AcsClient, device: str, task: Mapping[str, object]) -> str | None:
    """Ask the device now. The server's time of the order when the device
    answered, else ``None``; nothing stays queued."""
    done, task_id, ordered_at = client.create_task(
        device, task, queued_seconds=client.config.queued_change_seconds
    )
    if done and task_fault(client, device, task_id) is None:
        return ordered_at
    withdraw(client, device, task_id)
    return None


def fresh(client: AcsClient, device: str, task: Mapping[str, object]) -> bool:
    return ask(client, device, task) is not None


def read_values(paths: Iterable[str]) -> dict[str, object]:
    return {"name": "getParameterValues", "parameterNames": sorted(paths)}


def refresh_object(path: str) -> dict[str, object]:
    return {"name": "refreshObject", "objectName": path}


def document(client: AcsClient, device: str, paths: Iterable[str]) -> Mapping[str, Any]:
    found = client.device(device, ["_id", *paths])
    if found is None:
        raise Refused(Status.TERMINAL, "device_not_found")
    return found


def confirmed(
    client: AcsClient, device: str, paths: Iterable[str]
) -> tuple[str | None, Mapping[str, Any]]:
    """``(read_at, document)``. ``read_at`` is set only when every parameter
    that exists was read from the device for this call.

    The server can finish a read inside a session that began before it was
    asked, and then keeps what it had. Reading again is harmless, so it is."""
    names = sorted(set(paths))
    for turn in range(_READ_TURNS):
        if turn:
            time.sleep(_READ_PAUSE)
        ordered_at = ask(client, device, read_values(names))
        found = document(client, device, names)
        if ordered_at is None:
            break
        times = [
            str(entry.get("_timestamp", ""))
            for entry in (node(found, name) for name in names)
            if entry is not None and "_value" in entry
        ]
        if all(read >= ordered_at for read in times):
            return min(times, default=ordered_at), found
    return None, found


def answers_again(client: AcsClient, device: str, path: str) -> bool:
    """After a repair the server and the device need a moment to meet again."""
    for turn in range(_REPAIR_TURNS):
        if turn:
            time.sleep(_REPAIR_PAUSE)
        if fresh(client, device, read_values([path])):
            return True
    return False


Sent = ProvisioningResult | tuple[bool, str]


def send(
    client: AcsClient,
    device: str,
    task: Mapping[str, object],
    *,
    queued_seconds: int | None = None,
) -> Sent:
    """Send one change once. ``(executed_now, task_id)``, or the final answer."""
    try:
        done, task_id, ordered_at = client.create_task(
            device,
            task,
            queued_seconds=queued_seconds or client.config.queued_change_seconds,
        )
    except NotSent as exc:
        return result(Status.RETRYABLE, exc.code)
    except Rejected as exc:
        return result(Status.TERMINAL, exc.code)
    except AcsError as exc:
        return result(Status.AMBIGUOUS, exc.code, LOST)
    # "202" is both "queued" and "tried and faulted", so look either way.
    try:
        fault = task_fault(client, device, task_id)
        if fault is not None:
            return failed(client, device, task_id, fault)
    except AcsError as exc:
        return result(Status.AMBIGUOUS, exc.code, task_id)
    return done, task_id if done else stamped(task_id, ordered_at)


def queued_at_server(task_id: str) -> ProvisioningResult:
    """The server holds the order, and may be handing it over right now. It is
    never reported as not sent, so it is never ordered a second time; it
    expires at the server, and can be cancelled."""
    return result(Status.PENDING, "waiting_for_device", task_id, waiting=True)


def stamped(task_id: str, ordered_at: str) -> str:
    """The number of a held order, with the server's time of the order."""
    return f"{task_id}@{ordered_at}"


def task_of(ref: str) -> str:
    return ref.partition("@")[0]


def connected_since_order(client: AcsClient, device: str, ref: str) -> bool | None:
    """Whether the device has connected since the order; ``None``: cannot tell.

    The server hands tasks over at the start of a session, so an order made
    after the device's last connection has not run. Without the stamped time
    only the second in the task number is known, and that second is a tie."""
    task_id, _, stamp = ref.partition("@")
    try:
        if stamp:
            ordered, slack = datetime.fromisoformat(stamp), 0
        elif len(task_id) == 24:
            ordered, slack = datetime.fromtimestamp(int(task_id[:8], 16), UTC), 1
        else:
            return None
        found = client.device(device, ["_lastInform"]) or {}
        last = datetime.fromisoformat(str(found.get("_lastInform")))
    except (ValueError, TypeError, OverflowError, AcsError):
        return None
    if last < ordered:
        return False
    return True if last >= ordered + timedelta(seconds=slack) else None


def expired_unrun(
    client: AcsClient, device: str, ref: str
) -> ProvisioningResult | None:
    """An order that is gone and that the device never came to take."""
    if connected_since_order(client, device, ref) is False:
        return result(Status.TERMINAL, "expired_not_run", ref)
    return None


def still_queued(
    client: AcsClient,
    device: str,
    same_as: Callable[[Mapping[str, Any]], bool],
    ref: str,
) -> ProvisioningResult | None:
    """For ``observe``: the task is still there, or a fault of it is."""
    wanted = task_of(ref)
    for item in waiting(client, device):
        task_id = str(item.get("_id"))
        if task_id == wanted or same_as(item):
            fault = task_fault(client, device, task_id)
            if fault is not None:
                return failed(client, device, task_id, fault)
            kept = ref if task_id == wanted else task_id
            return result(Status.PENDING, ref=kept, waiting=True)
    fault = task_fault(client, device, wanted) if wanted and wanted != LOST else None
    return None if fault is None else failed(client, device, wanted, fault)


def _after_send(
    check: Callable[[], ProvisioningResult], ref: str
) -> ProvisioningResult:
    """A failed read-back leaves the change to ``observe``, never a resend."""
    try:
        return check()
    except (AcsError, Refused) as exc:
        return result(Status.PENDING, exc.code, ref)


def _refuse_hidden(client: AcsClient, paths: Iterable[str]) -> None:
    """A password travels by reference only, in ``set``, never in clear."""
    if any(client.config.hides(path) for path in paths):
        raise Refused(Status.TERMINAL, "secret_in_clear")


def _no_answer() -> Refused:
    return Refused(Status.RETRYABLE, "device_not_answering")


# -- parameters ----------------------------------------------------------------


class SetValues:
    """``{"device", "expect": {path: value}, "set": {path: typed value},
    "set_by_ref": [{"path", "secret_ref", "type"}]}``; one of the last two."""

    def __init__(
        self, step: Mapping[str, object], secrets: Mapping[str, object]
    ) -> None:
        given = set(step) & {"set", "set_by_ref"}
        _exact(step, "device", "expect", *given)
        self.device = device_ref(step["device"])
        self.expect = {path_of(k): v for k, v in _mapping(step["expect"]).items()}
        self.wished: dict[str, tuple[object, str]] = {}
        self.write_only: set[str] = set()
        for path, spec in _mapping(step.get("set", {})).items():
            if not isinstance(spec, Mapping) or set(spec) != {"value", "type"}:
                raise _invalid()
            self.wished[path_of(path)] = self._typed(spec, secrets)
        references = step.get("set_by_ref", [])
        if not isinstance(references, list | tuple):
            raise _invalid()
        for item in references:
            entry = _mapping(item)
            _exact(entry, "path", "secret_ref", "type")
            path = path_of(entry["path"])
            if path in self.wished:
                raise _invalid()
            spec = {"secret": entry["secret_ref"], "type": entry["type"]}
            self.wished[path] = self._typed(spec, secrets)
            self.write_only.add(path)
        if not self.wished:
            raise _invalid()
        self.task: dict[str, object] = {
            "name": "setParameterValues",
            "parameterValues": [
                [path, value, kind]
                for path, (value, kind) in sorted(self.wished.items())
            ],
        }

    @staticmethod
    def _typed(
        spec: Mapping[str, object], secrets: Mapping[str, object]
    ) -> tuple[object, str]:
        try:
            return typed_value(spec, secrets)
        except SettingsInvalid as exc:
            # A secret that is not available yet means nothing was sent.
            status = (
                Status.RETRYABLE if str(exc) == "secret_missing" else Status.TERMINAL
            )
            raise Refused(status, str(exc)) from None

    @property
    def readable(self) -> set[str]:
        return set(self.wished) - self.write_only

    def holds(self, found: Mapping[str, Any]) -> bool:
        return all(matches(found, p, *self.wished[p]) for p in self.readable)

    def _require_parameters(self, found: Mapping[str, Any], answered: bool) -> None:
        """The server accepts a write to a parameter the device does not have
        and reports success, so an unknown one is refused before sending."""
        for path in self.wished:
            entry = node(found, path)
            if entry is None or "_value" not in entry:
                if answered:
                    raise Refused(Status.TERMINAL, "parameter_unknown")
                raise Refused(Status.RETRYABLE, "parameter_not_yet_read")
            if entry.get("_writable") is False:
                raise Refused(Status.TERMINAL, "parameter_read_only")

    def apply(self, client: AcsClient) -> ProvisioningResult:
        _refuse_hidden(client, self.readable | set(self.expect))
        document(client, self.device, [])
        queued = admit(client, self.device, self.task)
        if queued is not None:
            return queued
        # Passwords are read only before sending: that makes the server's copy
        # what the device shows, so that it does send the new one.
        read_at, found = confirmed(
            client, self.device, set(self.wished) | set(self.expect)
        )
        self._require_parameters(found, read_at is not None)
        if self.write_only and read_at is None:
            raise _no_answer()
        if read_at and not self.write_only and self.holds(found):
            return result(Status.SUCCEEDED, changed=False, confirmed_at=read_at)
        if not all(matches(found, p, v) for p, v in self.expect.items()):
            raise Refused(Status.TERMINAL, "state_differs")
        if read_at is None and self.holds(found):
            raise _no_answer()  # a stored copy is not a confirmation
        sent = send(client, self.device, self.task)
        if isinstance(sent, ProvisioningResult):
            return sent
        done, task_id = sent
        if not done:
            if self.write_only:
                return queued_at_server(task_id)
            compared = "stored" if read_at is None else "device"
            return result(
                Status.PENDING, ref=task_id, waiting=True, compared_with=compared
            )

        def check() -> ProvisioningResult:
            readable = self.readable | set(self.expect) - self.write_only
            after_at, after = None, found
            if self.readable:
                after_at, after = confirmed(client, self.device, readable)
                if after_at is None:
                    return result(Status.PENDING, "read_back_pending", task_id)
                if not self.holds(after):
                    return result(Status.AMBIGUOUS, "read_back_differs", task_id)
            if self.write_only:
                return result(
                    Status.SUCCEEDED,
                    NOT_CHECKABLE,
                    task_id,
                    changed=True,
                    outcome=NOT_CHECKABLE,
                    not_checked=len(self.write_only),
                )
            return result(
                Status.SUCCEEDED, ref=task_id, changed=True, confirmed_at=after_at
            )

        return _after_send(check, task_id)

    def observe(self, client: AcsClient, ref: str) -> ProvisioningResult:
        queued = still_queued(
            client, self.device, lambda t: same_task(t, self.task), ref
        )
        if queued is not None:
            return queued
        if self.readable:
            read_at, found = confirmed(client, self.device, self.readable)
            if read_at is None:
                return result(Status.PENDING, "read_back_pending", ref or None)
            if not self.holds(found):
                return result(Status.NOT_FOUND, "not_applied")
            if not self.write_only:
                return result(Status.SUCCEEDED, changed=True, confirmed_at=read_at)
        # A password cannot be read back, and no stored copy proves it arrived.
        return result(Status.NOT_FOUND, "cannot_tell")


# -- objects -------------------------------------------------------------------


class AddObject:
    """``{"device", "object", "expect_instances": [numbers]}``."""

    def __init__(
        self, step: Mapping[str, object], secrets: Mapping[str, object]
    ) -> None:
        _exact(step, "device", "object", "expect_instances")
        self.device = device_ref(step["device"])
        self.object = path_of(step["object"])
        self.expected = _int_list(step["expect_instances"])
        self.task: dict[str, object] = {
            "name": "addObject",
            "objectName": self.object,
        }

    def _instances(self, client: AcsClient) -> tuple[bool, frozenset[int]]:
        answered = fresh(client, self.device, refresh_object(self.object))
        found = document(client, self.device, [self.object])
        return answered, instances_of(found, self.object)

    def _verdict(self, found: frozenset[int], ref: str) -> ProvisioningResult:
        new = found - self.expected
        if len(new) == 1 and self.expected <= found:
            return result(Status.SUCCEEDED, ref=ref or None, instance=min(new))
        if found == self.expected:
            return result(Status.NOT_FOUND, "not_applied")
        return result(Status.NOT_FOUND, "cannot_tell")

    def apply(self, client: AcsClient) -> ProvisioningResult:
        document(client, self.device, [])
        queued = admit(client, self.device, self.task)
        if queued is not None:
            return queued
        answered, found = self._instances(client)
        if not answered:
            raise _no_answer()
        if found != self.expected:
            raise Refused(Status.TERMINAL, "state_differs")
        order = send(client, self.device, self.task)
        if isinstance(order, ProvisioningResult):
            return self._after_fault(client, order)
        done, sent = order
        if not done:
            return result(Status.PENDING, ref=sent, waiting=True)

        def check() -> ProvisioningResult:
            answered, after = self._instances(client)
            if not answered:
                return result(Status.PENDING, "read_back_pending", sent)
            verdict = self._verdict(after, sent)
            if verdict.status is Status.NOT_FOUND:
                # From `apply`, "not found" would be final in the engine.
                return result(Status.AMBIGUOUS, verdict.error_code, sent)
            return verdict

        return _after_send(check, sent)

    def _after_fault(
        self, client: AcsClient, answer: ProvisioningResult
    ) -> ProvisioningResult:
        """A fault after an add says nothing about the row: the device can make
        it and then fault while the server reads it. The rows decide."""
        if answer.error_code != "device_fault":
            return answer
        ref = answer.provider_operation_ref
        try:
            answered, found = self._instances(client)
        except (AcsError, Refused):
            return result(Status.AMBIGUOUS, "cannot_tell", ref)
        new = sorted(found - self.expected)
        if not new:
            if answered and found == self.expected:
                return answer  # refused, and nothing was made
            return result(Status.AMBIGUOUS, "cannot_tell", ref)
        if answered and len(new) == 1 and self.expected <= found:
            return result(Status.SUCCEEDED, "added_with_fault", ref, instance=new[0])
        return result(Status.AMBIGUOUS, "half_done", ref, instances=new)

    def observe(self, client: AcsClient, ref: str) -> ProvisioningResult:
        queued = still_queued(
            client, self.device, lambda t: same_task(t, self.task), ref
        )
        if queued is not None:
            return self._after_fault(client, queued)
        answered, found = self._instances(client)
        if not answered:
            return result(Status.PENDING, "read_back_pending", ref or None)
        return self._verdict(found, ref)


class RemoveObject:
    """``{"device", "object": instance path, "expect": {path: value}}``.

    ``expect`` must identify the instance: servers and devices reuse numbers.
    """

    def __init__(
        self, step: Mapping[str, object], secrets: Mapping[str, object]
    ) -> None:
        _exact(step, "device", "object", "expect")
        self.device = device_ref(step["device"])
        self.object = path_of(step["object"])
        self.parent, _, number = self.object.rpartition(".")
        self.expect = {path_of(k): v for k, v in _mapping(step["expect"]).items()}
        if (
            not self.parent
            or not number.isdigit()
            or not self.expect
            or not all(p.startswith(self.object + ".") for p in self.expect)
        ):
            raise _invalid()
        self.number = int(number)
        self.task: dict[str, object] = {
            "name": "deleteObject",
            "objectName": self.object,
        }

    def _read(self, client: AcsClient) -> tuple[bool, Mapping[str, Any]]:
        answered = fresh(client, self.device, refresh_object(self.parent))
        return answered, document(client, self.device, [self.parent])

    def apply(self, client: AcsClient) -> ProvisioningResult:
        document(client, self.device, [])
        queued = admit(client, self.device, self.task)
        if queued is not None:
            return queued
        _refuse_hidden(client, self.expect)
        answered, found = self._read(client)
        if not answered:
            raise _no_answer()
        if self.number not in instances_of(found, self.parent):
            return result(Status.SUCCEEDED, changed=False)
        if not all(matches(found, p, v) for p, v in self.expect.items()):
            raise Refused(Status.TERMINAL, "state_differs")
        order = send(client, self.device, self.task)
        if isinstance(order, ProvisioningResult):
            return order
        done, sent = order
        if not done:
            return result(Status.PENDING, ref=sent, waiting=True)

        def check() -> ProvisioningResult:
            read, after = self._read(client)
            if not read:
                return result(Status.PENDING, "read_back_pending", sent)
            if self.number in instances_of(after, self.parent):
                return result(Status.AMBIGUOUS, "read_back_differs", sent)
            return result(Status.SUCCEEDED, ref=sent, changed=True)

        return _after_send(check, sent)

    def observe(self, client: AcsClient, ref: str) -> ProvisioningResult:
        queued = still_queued(
            client, self.device, lambda t: same_task(t, self.task), ref
        )
        if queued is not None:
            return queued
        answered, found = self._read(client)
        if not answered:
            return result(Status.PENDING, "read_back_pending", ref or None)
        if self.number in instances_of(found, self.parent):
            return result(Status.NOT_FOUND, "not_applied")
        return result(Status.SUCCEEDED, changed=True)


# -- reboot and factory reset ---------------------------------------------------


class Restart:
    """``{"device", "expect_marker": last boot the caller knows, or null}``.

    The server records when a device last booted (or bootstrapped). A different
    moment from the expected one means it has restarted since the decision, so
    a repeated or late order does nothing. A reboot may wait for the device.
    """

    kind = "reboot"

    def __init__(
        self, step: Mapping[str, object], secrets: Mapping[str, object]
    ) -> None:
        _exact(step, "device", "expect_marker")
        self._load(step)

    def _load(self, step: Mapping[str, object]) -> None:
        self.device = device_ref(step["device"])
        marker = step["expect_marker"]
        if marker is not None and not isinstance(marker, str):
            raise _invalid()
        self.expected = marker
        self.task: dict[str, object] = {"name": self.kind}

    def _marker(self, client: AcsClient) -> object:
        key = _MARKERS[self.kind]
        return document(client, self.device, [key]).get(key)

    def _require_expected(self, client: AcsClient) -> None:
        if self._marker(client) != self.expected:
            raise Refused(Status.TERMINAL, "state_differs")

    def apply(self, client: AcsClient) -> ProvisioningResult:
        document(client, self.device, [])
        queued = admit(client, self.device, self.task)
        if queued is not None:
            return queued
        self._require_expected(client)
        sent = send(client, self.device, self.task)
        if isinstance(sent, ProvisioningResult):
            return sent
        # Done only once the device reports that it came back.
        done, task_id = sent
        return result(Status.PENDING, ref=task_id, waiting=not done)

    def observe(self, client: AcsClient, ref: str) -> ProvisioningResult:
        queued = still_queued(
            client, self.device, lambda t: same_task(t, self.task), ref
        )
        if queued is not None:
            return queued
        if self._marker(client) != self.expected:
            return result(Status.SUCCEEDED, ref=ref or None, restarted=True)
        unrun = expired_unrun(client, self.device, ref)
        return unrun or result(Status.AMBIGUOUS, "restart_not_seen", ref or None)


class FactoryReset(Restart):
    """``{"device", "expect_marker", "probe": a parameter the device has}``.

    Never waits: the device must answer a read of ``probe`` first, and an order
    it does not take at once is withdrawn.
    """

    kind = "factoryReset"

    def __init__(
        self, step: Mapping[str, object], secrets: Mapping[str, object]
    ) -> None:
        _exact(step, "device", "expect_marker", "probe")
        self._load(step)
        self.probe = path_of(step["probe"])

    def apply(self, client: AcsClient) -> ProvisioningResult:
        _refuse_hidden(client, [self.probe])
        document(client, self.device, [])
        queued = admit(client, self.device, self.task)
        if queued is not None:
            return queued
        read_at, _found = confirmed(client, self.device, [self.probe])
        if read_at is None:
            raise _no_answer()
        self._require_expected(client)
        sent = send(client, self.device, self.task, queued_seconds=NEVER_QUEUE_SECONDS)
        if isinstance(sent, ProvisioningResult):
            return sent
        done, task_id = sent
        if not done:
            return queued_at_server(task_id)
        return result(Status.PENDING, ref=task_id)


# -- firmware -------------------------------------------------------------------


class Download:
    """``{"device", "file_name", "sha256", "version_path", "expect_version",
    "wish_version", "observe_every_seconds"}``.

    The last one is the caller's promise to observe the order that often: the
    server cannot be told not to repeat a failed download, so only an observer
    removes the fault before the repeat. An order without the promise, or with
    one too slow for this server's retry wait, is refused.

    The file is a firmware image the server holds, recorded for this device's
    maker and model and the wished version, with the stated checksum. The order
    never waits for a device. A failed download leaves a fault from which the
    server downloads again by itself; finding it, we remove it.
    """

    def __init__(
        self, step: Mapping[str, object], secrets: Mapping[str, object]
    ) -> None:
        _exact(
            step,
            "device",
            "file_name",
            "sha256",
            "version_path",
            "expect_version",
            "wish_version",
            "observe_every_seconds",
        )
        every = step["observe_every_seconds"]
        if type(every) is not int or every < 1:
            raise _invalid()
        self.every = every
        self.device = device_ref(step["device"])
        self.path = path_of(step["version_path"])
        name, checksum = step["file_name"], step["sha256"]
        wished = step["wish_version"]
        if not all(isinstance(t, str) and t for t in (name, checksum, wished)):
            raise _invalid()
        self.name = device_ref(name)
        self.checksum = str(checksum).lower()
        self.expected = step["expect_version"]
        self.wished = wished
        self.task: dict[str, object] = {
            "name": "download",
            "fileName": self.name,
            "fileType": FIRMWARE_TYPE,
        }

    def _version(self, client: AcsClient) -> tuple[str | None, object]:
        read_at, found = confirmed(client, self.device, [self.path])
        return read_at, value_of(found, self.path)

    def _require_file(self, client: AcsClient) -> None:
        identity = document(client, self.device, ["_deviceId"]).get("_deviceId") or {}
        record = client.file_record(self.name)
        if record is None:
            raise Refused(Status.TERMINAL, "file_unknown")
        stated = record.get("metadata") or {}
        wished = {
            "fileType": FIRMWARE_TYPE,
            "oui": identity.get("_OUI"),
            "productClass": identity.get("_ProductClass"),
            "version": self.wished,
        }
        if any(not v or stated.get(k) != v for k, v in wished.items()):
            raise Refused(Status.TERMINAL, "file_mismatch")
        if client.file_sha256(self.name) != self.checksum:
            raise Refused(Status.TERMINAL, "file_checksum")

    def _faults(self, client: AcsClient) -> list[Mapping[str, Any]]:
        """Faults that would download this file again, whatever their task."""
        wanted = ["download", FIRMWARE_TYPE, self.name]
        out: list[Mapping[str, Any]] = []
        for fault in client.faults(self.device):
            try:
                steps = json.loads(str(fault.get("provisions", "[]")))
            except ValueError:
                continue
            if str(fault.get("channel", "")).startswith("task_") and any(
                isinstance(s, list) and s[:3] == wanted for s in steps
            ):
                out.append(fault)
        return out

    def _end(self, client: AcsClient) -> ProvisioningResult | None:
        answers = [
            failed(client, self.device, str(f["channel"])[5:], f)
            for f in self._faults(client)
        ]
        return answers[-1] if answers else None

    def apply(self, client: AcsClient) -> ProvisioningResult:
        wait = client.config.server_retry_delay_seconds
        if self.every > min(MAX_OBSERVE_SECONDS, wait // _OBSERVE_MARGIN):
            raise Refused(Status.TERMINAL, "observe_interval_too_long")
        _refuse_hidden(client, [self.path])
        document(client, self.device, [])
        queued = admit(client, self.device, self.task)
        if queued is not None:
            return queued
        read_at, version = self._version(client)
        if read_at is None:
            raise _no_answer()
        if same(version, self.wished):
            return result(Status.SUCCEEDED, changed=False, confirmed_at=read_at)
        if not same(version, self.expected):
            raise Refused(Status.TERMINAL, "state_differs")
        self._require_file(client)
        old = self._end(client)  # an earlier order's repeats would be a second one
        if old is not None and old.error_code == "task_not_withdrawn":
            raise Refused(Status.RETRYABLE, "old_order_not_withdrawn")
        sent = send(client, self.device, self.task, queued_seconds=NEVER_QUEUE_SECONDS)
        if isinstance(sent, ProvisioningResult):
            return sent
        done, task_id = sent
        if not done:
            return result(
                Status.PENDING,
                "waiting_for_device",
                task_id,
                waiting=True,
                observe_every_seconds=self.every,
            )
        return result(Status.PENDING, ref=task_id, observe_every_seconds=self.every)

    def observe(self, client: AcsClient, ref: str) -> ProvisioningResult:
        queued = still_queued(
            client, self.device, lambda t: same_task(t, self.task), ref
        )
        if queued is not None:
            return queued
        ended = self._end(client)
        if ended is not None:
            return ended
        read_at, version = self._version(client)
        if read_at is None or not same(version, self.wished):
            unrun = expired_unrun(client, self.device, ref)
            if unrun is not None:
                return unrun
        if read_at is None:
            return result(Status.PENDING, "read_back_pending", ref or None)
        if same(version, self.wished):
            return result(
                Status.SUCCEEDED, ref=ref or None, changed=True, confirmed_at=read_at
            )
        return result(Status.AMBIGUOUS, "version_not_seen", ref or None)


# -- generated preset and script ------------------------------------------------


def automation_state(client: AcsClient, wished: Automation) -> str:
    """``current``, ``missing``, ``differs`` or ``hand_made``."""
    provisions = client.provisions(wished.name)
    presets = client.presets(wished.name)
    if not provisions and not presets:
        return "missing"
    script = str(provisions[0].get("script", "")) if provisions else ""
    if provisions and not is_generated(script):
        return "hand_made"
    if script != wished.script or not presets:
        return "differs"
    return "current" if preset_matches(presets[0], wished.preset) else "differs"


def devices_matching(client: AcsClient, wished: Automation) -> list[str]:
    """Exactly the devices the condition names."""
    found = []
    for row in client.matching_devices(wished.query):
        identity = row.get("_deviceId") or {}
        tags = row.get("_tags") or []
        if all(
            value in tags
            if field == "tag"
            else identity.get(IDENTITY_FIELDS[field]) == value
            for field, value in wished.match.items()
        ):
            found.append(str(row.get("_id")))
    return found


def _service_answers(client: AcsClient, devices: list[str], path: str) -> str | None:
    """A device whose session the server completes now, if any of the first few."""
    for device in devices[:3]:
        if fresh(client, device, read_values([path])):
            return device
    return None


def _content(
    scripts: list[dict[str, Any]], presets: list[dict[str, Any]]
) -> tuple[str | None, dict[str, Any] | None]:
    """A version as the server holds it, without the server's own number."""
    script = str(scripts[0].get("script", "")) if scripts else None
    preset = presets[0] if presets else None
    if preset is not None:
        preset = {k: v for k, v in preset.items() if k != "_id"}
    return script, preset


def _version(script: str | None, preset: Mapping[str, object] | None) -> str:
    """A short name for a version, safe to show: a digest, never the content."""
    if script is None and preset is None:
        return "none"
    text = json.dumps([script, preset], sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:12]


class PutAutomation:
    """``{"settings", "expect_state", "expect_devices"}`` and, when needed,
    ``"confirmed_devices"`` and ``"replace_hand_made"``; see ``scripts.render``."""

    def __init__(
        self, step: Mapping[str, object], secrets: Mapping[str, object]
    ) -> None:
        optional = set(step) & {"confirmed_devices", "replace_hand_made"}
        _exact(step, "settings", "expect_state", "expect_devices", *optional)
        try:
            self.wished = render(step["settings"])
        except SettingsInvalid as exc:
            raise Refused(Status.TERMINAL, str(exc)) from None
        self.expect_state = step["expect_state"]
        self.expect_devices = step["expect_devices"]
        self.confirmed = step.get("confirmed_devices")
        self.replace = step.get("replace_hand_made")
        if type(self.expect_devices) is not int:
            raise _invalid()
        self.device = f"automation/{self.wished.name}"

    def _checks(self, client: AcsClient, before: str) -> list[str]:
        prefix = client.config.automation_prefix
        if prefix is None:
            raise Refused(Status.TERMINAL, "automation_prefix_missing")
        if any(client.config.hides(path) for path in self.wished.paths):
            raise Refused(Status.TERMINAL, "password_in_script")
        name = self.wished.name
        foreign = before == "hand_made" or not name.startswith(prefix)
        if foreign and self.replace != name:
            raise Refused(Status.TERMINAL, "not_ours")
        if before != self.expect_state:
            raise Refused(Status.TERMINAL, "state_differs")
        devices = devices_matching(client, self.wished)
        if len(devices) != self.expect_devices:
            raise Refused(Status.TERMINAL, "device_count_differs")
        over = len(devices) > client.config.automation_device_limit
        if over and self.confirmed != len(devices):
            raise Refused(Status.TERMINAL, "confirmation_required")
        return devices

    def _restore(
        self,
        client: AcsClient,
        scripts: list[dict[str, Any]],
        presets: list[dict[str, Any]],
    ) -> None:
        if presets:
            old = {k: v for k, v in presets[0].items() if k != "_id"}
            client.put_preset(self.wished.name, old)
        else:
            client.delete_preset(self.wished.name)
        if scripts:
            client.put_provision(self.wished.name, str(scripts[0].get("script", "")))
        else:
            client.delete_provision(self.wished.name)

    def _versions(
        self, scripts: list[dict[str, Any]], presets: list[dict[str, Any]]
    ) -> dict[str, str]:
        return {
            "previous_version": _version(*_content(scripts, presets)),
            "wished_version": _version(self.wished.script, self.wished.preset),
        }

    def _settle(
        self,
        client: AcsClient,
        scripts: list[dict[str, Any]],
        presets: list[dict[str, Any]],
    ) -> ProvisioningResult:
        """A write without its answer. Read; put the old version back only over
        a half state of our own two writes, else say unknown and name both."""
        name = self.wished.name
        versions = self._versions(scripts, presets)
        unknown = result(Status.AMBIGUOUS, "unknown", name, **versions)
        old_script, old_preset = _content(scripts, presets)
        try:
            script, preset = _content(client.provisions(name), client.presets(name))
        except AcsError:
            return unknown
        script_old, script_new = script == old_script, script == self.wished.script
        preset_old = preset == old_preset
        preset_new = preset is not None and preset_matches(preset, self.wished.preset)
        if not ((script_old or script_new) and (preset_old or preset_new)):
            return unknown  # somebody else wrote here
        if (script_new and preset_new) or (script_old and preset_old):
            return unknown  # one whole version: a person, or `observe`, decides
        try:
            if not preset_old:
                if old_preset is None:
                    client.delete_preset(name)
                else:
                    client.put_preset(name, old_preset)
            if not script_old:
                if old_script is None:
                    client.delete_provision(name)
                else:
                    client.put_provision(name, old_script)
            restored = _content(client.provisions(name), client.presets(name)) == (
                old_script,
                old_preset,
            )
        except AcsError:
            restored = False
        if restored:
            return result(Status.TERMINAL, "half_written_restored", **versions)
        return result(Status.AMBIGUOUS, "restore_failed", name, **versions)

    def apply(self, client: AcsClient) -> ProvisioningResult:
        name = self.wished.name
        before = automation_state(client, self.wished)
        if before == "current":
            return result(Status.SUCCEEDED, changed=False)
        devices = self._checks(client, before)
        scripts, presets = client.provisions(name), client.presets(name)
        path = self.wished.paths[0]
        witness = _service_answers(client, devices, path)
        written = False
        try:
            client.put_provision(name, self.wished.script)
            written = True
            client.put_preset(name, self.wished.preset)
        except NotSent as exc:
            if not written:
                return result(Status.RETRYABLE, exc.code)
            return self._settle(client, scripts, presets)
        except Rejected as exc:
            if not written:
                return result(Status.TERMINAL, exc.code)
            return self._settle(client, scripts, presets)
        except AcsError:
            return self._settle(client, scripts, presets)

        def check() -> ProvisioningResult:
            broken = witness is not None and not fresh(
                client, witness, read_values([path])
            )
            if broken:
                try:
                    self._restore(client, scripts, presets)
                    restored = answers_again(client, str(witness), path)
                except AcsError:
                    restored = False
                if restored:
                    return result(Status.TERMINAL, "device_service_failed")
                return result(Status.AMBIGUOUS, "restore_failed", name)
            if automation_state(client, self.wished) != "current":
                return result(Status.AMBIGUOUS, "read_back_differs", name)
            return result(
                Status.SUCCEEDED,
                changed=True,
                replaced=before,
                devices=len(devices),
                device_service_checked=witness is not None,
            )

        return _after_send(check, name)

    def observe(self, client: AcsClient, ref: str) -> ProvisioningResult:
        if automation_state(client, self.wished) == "current":
            return result(Status.SUCCEEDED, changed=True, device_service_checked=False)
        name = self.wished.name
        script, preset = _content(client.provisions(name), client.presets(name))
        half = script == self.wished.script or (
            preset is not None and preset_matches(preset, self.wished.preset)
        )
        return result(
            Status.NOT_FOUND,
            "unknown" if half else "not_applied",
            found_version=_version(script, preset),
            wished_version=_version(self.wished.script, self.wished.preset),
        )


class RemoveAutomation:
    """``{"name"}``. Only a generated, unedited script is removed."""

    def __init__(
        self, step: Mapping[str, object], secrets: Mapping[str, object]
    ) -> None:
        _exact(step, "name")
        name = step["name"]
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            raise _invalid()
        self.name = name
        self.device = f"automation/{name}"

    def _present(self, client: AcsClient) -> bool:
        return bool(client.provisions(self.name) or client.presets(self.name))

    def apply(self, client: AcsClient) -> ProvisioningResult:
        if not self._present(client):
            return result(Status.SUCCEEDED, changed=False)
        prefix = client.config.automation_prefix
        found = client.provisions(self.name)
        if (
            prefix is None
            or not self.name.startswith(prefix)
            or not found
            or not is_generated(str(found[0].get("script", "")))
        ):
            raise Refused(Status.TERMINAL, "not_generated")
        try:
            client.delete_preset(self.name)
            client.delete_provision(self.name)
        except NotSent as exc:
            return result(Status.RETRYABLE, exc.code)
        except Rejected as exc:
            return result(Status.TERMINAL, exc.code)
        except AcsError as exc:
            return result(Status.AMBIGUOUS, exc.code, self.name)

        def check() -> ProvisioningResult:
            if self._present(client):
                return result(Status.AMBIGUOUS, "read_back_differs", self.name)
            return result(Status.SUCCEEDED, changed=True)

        return _after_send(check, self.name)

    def observe(self, client: AcsClient, ref: str) -> ProvisioningResult:
        if self._present(client):
            return result(Status.NOT_FOUND, "not_applied")
        return result(Status.SUCCEEDED, changed=True)


DEVICE_OPERATIONS: Final = {
    "parameters.set": SetValues,
    "object.add": AddObject,
    "object.remove": RemoveObject,
    "device.reboot": Restart,
}
RESET_OPERATIONS: Final = {"device.factory_reset": FactoryReset}
FIRMWARE_OPERATIONS: Final = {"firmware.download": Download}
AUTOMATION_OPERATIONS: Final = {
    "automation.put": PutAutomation,
    "automation.remove": RemoveAutomation,
}


# -- one change at a time --------------------------------------------------------

_busy: set[tuple[str, str]] = set()
_busy_guard = threading.Lock()


@contextmanager
def one_change(server: str, device: str) -> Iterator[None]:
    """Refuse a second change to one device in this process.

    Across processes this is the engine's job (one concurrency key per device);
    this only closes the gap between "nothing is waiting" and "task sent".
    """
    key = (server, device)
    with _busy_guard:
        if key in _busy:
            raise Refused(Status.RETRYABLE, "device_busy")
        _busy.add(key)
    try:
        yield
    finally:
        with _busy_guard:
            _busy.discard(key)


__all__ = [
    "AUTOMATION_OPERATIONS",
    "DEVICE_OPERATIONS",
    "FIRMWARE_OPERATIONS",
    "NOT_CHECKABLE",
    "RESET_OPERATIONS",
    "Refused",
    "automation_state",
    "devices_matching",
    "device_ref",
    "fresh",
    "instances_of",
    "one_change",
    "path_of",
    "read_values",
    "result",
    "same",
    "value_of",
]
