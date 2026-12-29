"""What may be sent to equipment, and how much of it.

* Nothing is sent to any server or device until a person turns it on for its
  connection: the chosen devices, or all of them. ``gate`` is that rule, and
  the integrator asks it for every change to any equipment.
* For a sign-in server nothing is planned either.
* A login another program made is sent nothing until it is taken over.
* A switch-off for non-payment wished while that was not allowed, or while
  nobody charged, is never sent; it is worked out again.
* What takes something from a customer is counted over 24 hours of the
  database's clock, and past the limit the server is stopped. Putting a login
  back on waits for no limit and no stop.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_network_control import connections, kinds, settings
from dotmac_network_control.models import (
    DeviceAccess,
    DeviceChange,
    DeviceRestart,
    DeviceSection,
    SendPolicy,
)

#: The device type of a router login.
SIGN_IN: Final = "radius"
#: A server never sent to: nothing goes.
NOTHING: Final = "nothing"
#: Only logins switched off from here are put back on.
PUT_BACK: Final = "back"
CHOSEN: Final = "chosen"
ALL: Final = "all"
#: Whether this company charges. Its entry's target is
#: ``(db, tenant_id) -> bool``; unanswered means no.
CHARGING_ON: Final = "network_control.charging_on"
#: Have these logins decided again by the owner of their services. Its entry's
#: target is ``(db, tenant_id, login_ids) -> None``.
DECIDE_AGAIN: Final = "network_control.decide_again"
#: Asked before anything wished is planned or sent: is it still true? Its
#: entry's target is ``(db, tenant_id, device_ref, section, harm, values) ->
#: str``, why it may not go now, or "".
STILL_WANTED: Final = "network_control.still_wanted"
NOT_ASKED: Final = "not sent: whether it is still wanted can't be asked"
RESTORE: Final = "restore"
#: Takes our mark off a login: it lessens what we hold, so sending need not be on.
GIVE_BACK: Final = "projection.give_back"
#: Reads a login and marks it ours: nothing is switched.
TAKE_OVER: Final = "projection.take_over"

PUTTING_BACK: Final = "not sent: only customers are put back on for this server"
HELD: Final = "not sent: switching off for non-payment was not allowed"
_LOG: Final = logging.getLogger(__name__)
UNASKED: Final = "not sent: whether charging is on could not be asked"
SHOWN_ONLY: Final = "not sent: sending is off for this server"
NOT_CHOSEN: Final = "not sent: this login is not chosen"
NOT_ADOPTED: Final = "not sent: this login has not been taken over"
CLOCK: Final = "not sent: the clock differs from the database's"
OVER: Final = "stopped: too many logins would lose something"
#: A person's stop holds everything back; the automatic one lets putting a
#: login back on go.
BY_PERSON: Final = "stopped by a person"
#: A person's next step after it: only putting customers back on goes.
ONLY_BACK: Final = "stopped: only customers are put back on"


OLT_CHANGE: Final = "olt.ont.change.v1"
OLT_NOT_OPENED: Final = "not sent: this OLT is not opened for writing"


def _setting(db: Session, tenant_id: UUID, spec: Any) -> Any:
    return resolve_value(db, settings.NETWORK_DOMAIN, spec.key, tenant_id=tenant_id)


def _entries(point: str) -> list[Any]:
    try:
        return list(active_contributions(point))
    except ContributionError:
        return []


def policy(db: Session, tenant_id: UUID, connection: str) -> SendPolicy | None:
    """The row that lets something go to this connection now, or none."""
    row = _row(db, tenant_id, connection)
    return None if row is None or not connections.counts(db, row) else row


def _row(db: Session, tenant_id: UUID, connection: str) -> SendPolicy | None:
    return db.scalar(
        select(SendPolicy)
        .where(SendPolicy.tenant_id == tenant_id, SendPolicy.connection == connection)
        .with_for_update()
    )


def policy_made(db: Session, tenant_id: UUID, connection: str) -> SendPolicy:
    found = _row(db, tenant_id, connection)
    if found is None:
        found = SendPolicy(
            id=uuid4(),
            tenant_id=tenant_id,
            connection=connection,
            mode=NOTHING,
            only_writer=False,
            unpaid_off=False,
            failures=0,
        )
        db.add(found)
        db.flush()
    return found


def database_now(db: Session) -> datetime:
    said = db.scalar(select(func.now()))
    assert said is not None
    return said if said.tzinfo else said.replace(tzinfo=UTC)


def clock_off(db: Session, tenant_id: UUID) -> bool:
    allowed = timedelta(
        minutes=int(_setting(db, tenant_id, settings.CLOCK_SKEW_MINUTES))
    )
    return abs(database_now(db) - datetime.now(UTC)) > allowed


class ChargingUnknown(ValueError):
    """Whether charging is on could not be asked. Not a no."""


def charging(db: Session, tenant_id: UUID) -> bool:
    """A yes from everyone asked, else no; nobody to ask is no. A question that
    fails is logged and raised: it is never read as an answer."""
    entries = _entries(CHARGING_ON)
    try:
        # its own savepoint: a question that fails leaves the run usable
        with db.begin_nested():
            return bool(entries) and all(
                entry.target(db, tenant_id) is True for entry in entries
            )
    except Exception as exc:
        _LOG.exception("whether charging is on could not be asked")
        raise ChargingUnknown(UNASKED) from exc


def unpaid_allowed(db: Session, tenant_id: UUID, connection: str) -> bool:
    found = policy(db, tenant_id, connection)
    return bool(found and found.unpaid_off) and charging(db, tenant_id)


def unpaid_off_wished(wanted: Mapping[str, Any]) -> bool:
    return bool(wanted) and not wanted.get("on") and bool(wanted.get("unpaid"))


def _login_section(db: Session, tenant_id: UUID, access_id: UUID) -> Any:
    return db.scalar(
        select(DeviceSection).where(
            DeviceSection.tenant_id == tenant_id,
            DeviceSection.access_id == access_id,
            DeviceSection.section == "login",
        )
    )


def not_wanted(
    db: Session,
    access: DeviceAccess,
    section: str,
    harm: str,
    values: Mapping[str, Any],
) -> str:
    """What the owner of the wish says against sending it now, or ""."""
    for entry in _entries(STILL_WANTED):
        try:
            # its own savepoint: a question that fails leaves the run usable
            with db.begin_nested():
                said = entry.target(
                    db, access.tenant_id, access.device_ref, section, harm, values
                )
        except Exception:
            return NOT_ASKED
        if said:
            return str(said)
    return ""


def sends_ends(db: Session, tenant_id: UUID, access: DeviceAccess) -> bool:
    """Whether a session of this login may be ended at its server at all."""
    found = policy(db, tenant_id, access.connection)
    if found is None or found.mode == NOTHING:
        return False
    return not _refused_by(found, access, "session", None)


def why_not(
    db: Session,
    access: DeviceAccess,
    section: DeviceSection,
    *,
    take_over: bool = False,
) -> str:
    """Why nothing is planned or sent for this part of a login, or "". A
    session is ended only where its login may be sent. Taking over writes
    nothing, so no hold stops it."""
    tenant_id = access.tenant_id
    login = (
        section
        if section.section == "login"
        else _login_section(db, tenant_id, access.id)
    )
    if login is not None and not take_over:
        if held := why_held(db, access, login):
            return held
    if not take_over:
        wanted = json.loads(section.wanted or "{}")
        applied = json.loads(section.applied) if section.applied else None
        harm = harm_of(section.section, wanted, applied)
        goes = wanted
        if section.difference and "parameters" in wanted:
            # a device's values: only what differs would be sent
            differ = set(section.difference.split(", "))
            goes = {
                "parameters": {
                    path: value
                    for path, value in wanted["parameters"].items()
                    if path in differ
                }
            }
        if said := not_wanted(db, access, section.section, harm, goes):
            return said
    found = policy(db, tenant_id, access.connection)
    if found is None or found.mode == NOTHING:
        return SHOWN_ONLY
    # who was switched off by us and may be on again is never left off by a
    # later "only put back on" or "stop choosing"
    if access.adopted_at is not None and restores(section):
        return ""
    if found.mode == PUT_BACK:
        return PUTTING_BACK
    if found.mode == CHOSEN and not access.send_chosen:
        return NOT_CHOSEN
    if access.adopted_at is None and not found.only_writer and not take_over:
        return NOT_ADOPTED
    return ""


def _blocks(wanted: Mapping[str, Any]) -> set[str]:
    said = (wanted.get("attributes") or {}).get("framed_route") or []
    return {str(one).split()[0] for one in ([said] if isinstance(said, str) else said)}


def _address_lost(applied: Mapping[str, Any], wanted: Mapping[str, Any]) -> bool:
    """A fixed address or delegated range the login had and no longer gets."""
    had = applied.get("attributes") or {}
    given = wanted.get("attributes") or {}
    return any(
        had.get(key) and had[key] != given.get(key)
        for key in ("framed_ipv4_address", "delegated_ipv6_prefix")
    )


def _floor(wanted: Mapping[str, Any]) -> tuple[int, int]:
    """The committed speed, (0, 0) where there is none."""
    said = str((wanted.get("attributes") or {}).get("rate_limit", "")).split(" ")
    try:
        up, down = said[-1].split("/") if len(said) > 1 else ("0", "0")
        return int(up.rstrip("k")), int(down.rstrip("k"))
    except ValueError:
        return 0, 0


def _speed(wanted: Mapping[str, Any]) -> tuple[int, int] | None:
    said = str((wanted.get("attributes") or {}).get("rate_limit", ""))
    try:
        up, down = said.split(" ")[0].split("/")
        return int(up.rstrip("k")), int(down.rstrip("k"))
    except ValueError:
        return None


def harm_of(
    section: str, wanted: Mapping[str, Any], applied: Mapping[str, Any] | None
) -> str:
    """What sending ``wanted`` takes from the customer."""
    if section != "login":
        # ended so that a login put back on leaves the message page
        if wanted.get("restore"):
            return RESTORE
        # off and staying off: ending its session takes nothing more from it
        return "" if wanted.get("stays_off") else "session"
    if wanted.get("moved"):
        return ""  # the server a login is moving from: it stands on the new one
    was_off = applied is not None and not applied.get("on")
    if not wanted.get("on"):
        return "" if was_off else "off"
    if was_off:
        return RESTORE
    if applied is None:
        return ""
    if applied.get("username") != wanted.get("username"):
        return "name"
    if applied.get("secret_version") != wanted.get("secret_version"):
        return "password"
    if _blocks(applied) - _blocks(wanted):
        return "block"
    if _address_lost(applied, wanted):
        return "address"
    if any(new < old for old, new in zip(_floor(applied), _floor(wanted), strict=True)):
        return "slower"
    old, new = _speed(applied), _speed(wanted)
    if old and new and (new[0] < old[0] or new[1] < old[1]):
        return "slower"
    return ""


def restores(section: DeviceSection) -> bool:
    if section.section != "login":
        return bool(json.loads(section.wanted or "{}").get("restore"))
    applied = json.loads(section.applied) if section.applied else None
    return harm_of("login", json.loads(section.wanted or "{}"), applied) == RESTORE


def _on_connection(tenant_id: UUID, connection: str) -> Any:
    return (
        DeviceAccess.tenant_id == tenant_id,
        DeviceAccess.connection == connection,
        DeviceAccess.device_type.in_(kinds.codes("sign_in")),
    )


def harm_left(db: Session, tenant_id: UUID, connection: str) -> int:
    """How many more may lose something within the running 24 hours."""
    total = db.scalar(
        select(func.count())
        .select_from(DeviceAccess)
        .where(
            *_on_connection(tenant_id, connection),
            DeviceAccess.adopted_at.is_not(None),
        )
    )
    share = int(total or 0) * int(_setting(db, tenant_id, settings.HARM_PERCENT))
    limit = min(
        int(_setting(db, tenant_id, settings.HARM_NUMBER)), max(1, share // 100)
    )
    done = db.scalar(
        select(func.count())
        .select_from(DeviceChange)
        .join(DeviceAccess, DeviceAccess.id == DeviceChange.access_id)
        .where(
            *_on_connection(tenant_id, connection),
            DeviceChange.tenant_id == tenant_id,
            DeviceChange.harm.not_in(("", RESTORE)),
            DeviceChange.sent_at >= database_now(db) - timedelta(hours=24),
        )
    )
    return limit - int(done or 0)


def sent_to(db: Session, tenant_id: UUID, connection: str) -> bool:
    """Whether any login of this server is held as ours."""
    return (
        db.scalar(
            select(DeviceAccess.id)
            .where(
                *_on_connection(tenant_id, connection),
                DeviceAccess.adopted_at.is_not(None),
            )
            .limit(1)
        )
        is not None
    )


def stop(db: Session, found: SendPolicy, why: str) -> None:
    if found.stopped_at is None:
        found.stopped_at = database_now(db)
        found.stopped_why = why[:120]
        db.flush()


def restart(db: Session, found: SendPolicy) -> None:
    found.stopped_at = found.stopped_why = None
    found.failures = 0
    db.flush()


def _asked_by(
    db: Session, tenant_id: UUID, command_id: str
) -> tuple[DeviceAccess | None, str, str]:
    """The device a queued send is for, what it takes from the customer and its
    operation. No device where the send is none this module made."""
    kind, _, rest = command_id.partition(":")
    try:
        record = UUID(rest.partition(":")[0])
    except ValueError:
        return None, "", ""
    harm, operation, access_id = "", "", record
    if kind in ("device-change", "device-restart"):
        row = db.get(DeviceChange if kind == "device-change" else DeviceRestart, record)
        if row is None or row.tenant_id != tenant_id:
            return None, "", ""
        access_id = row.access_id
        harm = getattr(row, "harm", "")
        if kind == "device-change":
            operation = str(json.loads(row.steps).get("operation", ""))
    elif kind != "device-reset":
        return None, "", ""
    access = db.get(DeviceAccess, access_id)
    if access is None or access.tenant_id != tenant_id:
        return None, "", ""
    return access, harm, operation


def takes_away_change(
    db: Session, tenant_id: UUID, capability_id: str, command_id: str
) -> bool:
    """Whether a queued device change only shuts access from outside or ends it
    earlier. Judged by what the change itself would set, never by the wish as
    it stands now."""
    kind, _, rest = command_id.partition(":")
    if kind != "device-change" or capability_id != "acs.device.change.v1":
        return False
    try:
        change = db.get(DeviceChange, UUID(rest.partition(":")[0]))
    except ValueError:
        return False
    if change is None or change.tenant_id != tenant_id:
        return False
    part = db.get(DeviceSection, change.section_id)
    if part is None or part.section != "remote_access" or not part.shut:
        return False
    said = json.loads(change.steps)
    body = said.get("input", {})
    if said.get("operation") != "parameters.set" or body.get("set_by_ref"):
        return False
    shut = json.loads(part.shut).get("parameters", {})
    expected = body.get("expect", {})
    for path, spec in (body.get("set") or {}).items():
        if spec == shut.get(path):
            continue
        if path in shut or not _earlier(spec.get("value"), expected.get(path)):
            return False
    return bool(body.get("set"))


def _earlier(said: object, than: object) -> bool:
    try:
        new = datetime.fromisoformat(str(said))
        old = datetime.fromisoformat(str(than))
        # read as the plan reads them: a time without a zone is UTC
        new, old = (t if t.tzinfo else t.replace(tzinfo=UTC) for t in (new, old))
        return new < old
    except (ValueError, TypeError):  # no readable time is not earlier
        return False


def _olt_shut(
    db: Session, connection: str, access: DeviceAccess | None, command_id: str
) -> str:
    """An OLT is written only where a person opened that one OLT, whatever the
    connection sends; and only at the address it is reached at now."""
    if access is None or access.connection != connection or not access.send_chosen:
        return OLT_NOT_OPENED
    kind, _, rest = command_id.partition(":")
    if kind == "device-change":
        row = db.get(DeviceChange, UUID(rest.partition(":")[0]))
        said = json.loads(row.steps)["input"] if row else {}
        if said.get("device_address") != access.address:
            return OLT_NOT_OPENED
    return ""


def gate(
    db: Session,
    tenant_id: UUID,
    connection: str,
    capability_id: str,
    command_id: str,
) -> str:
    """Why this change may not be sent to equipment now, or "". Asked by the
    integrator as it is queued and again as the connector is about to be
    called."""
    access, harm, operation = _asked_by(db, tenant_id, command_id)
    if capability_id in kinds.written("opened_one_by_one") and (
        why := _olt_shut(db, connection, access, command_id)
    ):
        return why
    if access is not None and operation not in (GIVE_BACK, TAKE_OVER):
        # a wish queued earlier: asked again with what is true now
        kind, _, rest = command_id.partition(":")
        if kind == "device-change":
            change = db.get(DeviceChange, UUID(rest.partition(":")[0]))
            part = change and db.get(DeviceSection, change.section_id)
            if change and part:
                values = json.loads(change.steps).get("input", {})
                if said := not_wanted(
                    db, access, part.section, change.harm, values.get("set", values)
                ):
                    return said
    found = policy(db, tenant_id, connection)
    if found is None or found.mode == NOTHING:
        return SHOWN_ONLY
    if access is not None and access.connection != connection:
        access = None
    if why := _refused_by(found, access, harm, operation):
        return why
    if access is not None and kinds.of(access.device_type).sign_in and harm == "off":
        login = _login_section(db, tenant_id, access.id)
        if login is not None:
            return why_held(db, access, login)
    return ""


def _refused_by(
    found: SendPolicy,
    access: DeviceAccess | None,
    harm: str | None,
    operation: str | None,
) -> str:
    """What the connection's own mode and stop refuse."""
    ours = access is not None and access.adopted_at is not None
    if not (ours and (harm == RESTORE or operation == GIVE_BACK)):
        if found.mode == PUT_BACK:
            return PUTTING_BACK
        if found.mode == CHOSEN and (access is None or not access.send_chosen):
            return NOT_CHOSEN
    if found.stopped_at is not None and (
        found.stopped_why == BY_PERSON or harm != RESTORE
    ):
        return f"not sent: {found.stopped_why}"
    return ""


def sends_values(db: Session, access: DeviceAccess) -> bool:
    """Whether a value given now would go to this device now. No lock: it is
    asked to draw a page too."""
    found = db.scalar(
        select(SendPolicy).where(
            SendPolicy.tenant_id == access.tenant_id,
            SendPolicy.connection == access.connection,
        )
    )
    if found is None or found.mode == NOTHING or not connections.counts(db, found):
        return False
    return not _refused_by(found, access, "", None)


def refuses_shutting(db: Session, access: DeviceAccess) -> str:
    """Why access to this device can't be shut from here now, or ""."""
    found = policy(db, access.tenant_id, access.connection)
    if found is None or found.mode == NOTHING:
        return SHOWN_ONLY
    return _refused_by(found, access, None, None)


def why_held(db: Session, access: DeviceAccess, login: DeviceSection) -> str:
    """Why a switch-off for non-payment may not be sent, or ""."""
    if not unpaid_off_wished(json.loads(login.wanted or "{}")):
        return HELD if login.held_at is not None else ""
    try:
        allowed = unpaid_allowed(db, access.tenant_id, access.connection)
    except ChargingUnknown:
        return UNASKED
    return "" if allowed and login.held_at is None else HELD


def stop_all(db: Session, tenant_id: UUID) -> None:
    """A person's stop: nothing more goes to any server or device."""
    for found in db.scalars(
        select(SendPolicy).where(SendPolicy.tenant_id == tenant_id).with_for_update()
    ):
        found.stopped_at = database_now(db)
        found.stopped_why = BY_PERSON
    db.flush()
    count_waiting(db, tenant_id)


def only_back(db: Session, found: SendPolicy) -> bool:
    """Lets putting back on go from a stopped server; False where it isn't
    stopped."""
    if found.stopped_at is None:
        return False
    found.stopped_why = ONLY_BACK
    db.flush()
    return True


def count_waiting(db: Session, tenant_id: UUID) -> None:
    """On each connection: how many logins switched off from here wait to be
    put back on, and since when the longest one has."""
    for found in db.scalars(
        select(SendPolicy).where(SendPolicy.tenant_id == tenant_id)
    ).all():
        sections = db.scalars(
            select(DeviceSection)
            .join(DeviceAccess, DeviceAccess.id == DeviceSection.access_id)
            .where(
                *_on_connection(tenant_id, found.connection),
                DeviceAccess.adopted_at.is_not(None),
                DeviceSection.tenant_id == tenant_id,
                DeviceSection.section == "login",
            )
        ).all()
        waiting = [row.wanted_at for row in sections if row.wanted and restores(row)]
        found.waiting_back = len(waiting)
        found.waiting_since = min(waiting) if waiting else None
    db.flush()


def may_go(db: Session, access: DeviceAccess, harm: str) -> str:
    """The limits, asked as a change is handed over."""
    tenant_id = access.tenant_id
    if clock_off(db, tenant_id):
        return CLOCK
    found = policy(db, tenant_id, access.connection)
    if found is not None and found.stopped_why == BY_PERSON:
        return f"not sent: {BY_PERSON}"
    if harm == RESTORE:
        return ""
    if found is None:
        return SHOWN_ONLY
    if found.stopped_at is not None:
        return f"not sent: {found.stopped_why}"
    if harm and harm_left(db, tenant_id, access.connection) < 1:
        stop(db, found, OVER)
        return OVER
    return ""


def stop_if_over(db: Session, tenant_id: UUID, pending: Mapping[str, int]) -> None:
    """Before a run hands anything over: where what waits would pass the limit,
    none of it goes. ``pending``: connection to how many would lose something."""
    for connection, count in pending.items():
        found = policy(db, tenant_id, connection)
        if found is not None and count > harm_left(db, tenant_id, connection):
            stop(db, found, OVER)


def ended(db: Session, tenant_id: UUID, connection: str, *, good: bool) -> None:
    """A handed-over change ended; too many failures in a row stop the server."""
    found = policy(db, tenant_id, connection)
    if found is None:
        return
    found.failures = 0 if good else found.failures + 1
    if found.failures >= int(_setting(db, tenant_id, settings.STOP_AFTER_FAILURES)):
        stop(db, found, "stopped: sends failed one after another")
    db.flush()


def unpaid_logins(db: Session, tenant_id: UUID, connection: str) -> list[str]:
    """The logins that non-payment would switch off."""
    rows = db.scalars(
        select(DeviceSection.wanted)
        .join(DeviceAccess, DeviceAccess.id == DeviceSection.access_id)
        .where(
            *_on_connection(tenant_id, connection),
            DeviceSection.tenant_id == tenant_id,
            DeviceSection.section == "login",
        )
    )
    said = (json.loads(wanted or "{}") for wanted in rows)
    return sorted(w["username"] for w in said if unpaid_off_wished(w))


def work_out_again(db: Session, tenant_id: UUID) -> int:
    """What was held and may now be sent is closed, never sent, and the owner
    of the service is asked to decide afresh."""
    held = db.execute(
        select(DeviceSection, DeviceAccess)
        .join(DeviceAccess, DeviceAccess.id == DeviceSection.access_id)
        .where(
            DeviceSection.tenant_id == tenant_id,
            DeviceSection.section == "login",
            DeviceSection.held_at.is_not(None),
        )
    ).all()
    again: list[UUID] = []
    for section, access in held:
        try:
            allowed = unpaid_allowed(db, tenant_id, access.connection)
        except ChargingUnknown:
            # this one waits; the run goes on for everybody else
            _LOG.warning("%s still held: %s", access.device_ref, UNASKED)
            continue
        if allowed:
            section.wanted, section.difference, section.held_at = "", None, None
            again.append(UUID(access.device_ref.partition(":")[2]))
    db.flush()
    if again:
        for entry in _entries(DECIDE_AGAIN):
            entry.target(db, tenant_id, tuple(again))
    return len(again)
