"""What devices should look like: wished, last seen, difference and changes.

Rules kept here:

* a part of a device has one writer, and no value is wished by two parts;
* a device takes one change at a time;
* a change is planned from a recent look, and what was seen is kept sealed;
* a change is handed over once; an uncertain result is looked up, never sent
  again;
* nothing changes by itself unless the settings say so, and a group changes one
  device first, then a few at a time, and stops at the first failure;
* a device taken off service is left as it is and nothing more is sent; once
  received back its wishes are cleared, it is reset, and it goes to nobody else
  until that is confirmed;
* a password or key is kept sealed and opened only as it is handed over.

No function here opens a connection. A ``Carrier`` does, and no transaction is
open while it does.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Protocol
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import acting
from dotmac_kernel.command_guard import under_a_rule
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.identity import normalize_serial
from dotmac_kernel.record_secrets import open_secret_of, put_secret
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import case, func, literal, select, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, object_session

from dotmac_network_control import (
    custody_events,
    kinds,
    message_page,
    olt_writes,
    reasons,
    sending,
    settings,
)
from dotmac_network_control.models import (
    OPEN_STATES,
    ChangeStatus,
    Custody,
    DeviceAccess,
    DeviceChange,
    DeviceRestart,
    DeviceRollout,
    DeviceSecret,
    DeviceSection,
    LoginMove,
    RolloutStatus,
    SignInProfile,
    SignIns,
    WireguardPeer,
)
from dotmac_network_control.sections import (
    NO_SPEED,
    OLT_WISH,
    LoginSwitch,
    Parameters,
    SectionError,
    SessionEnd,
    remote_access_values,
    row_field,
    section_of,
    speed_of,
)

#: How many devices one run looks at or changes.
BATCH: Final = 50
#: The one step that opens a session for a job.
OpenSession = Callable[[], AbstractContextManager[Session]]
#: The point other modules answer at: may this be sent to this device?
_LOG = logging.getLogger(__name__)
MAY_SEND: Final = "network_control.may_send"
#: Whose account a service is, as the portal signs it in. Its entry's target is
#: ``(db, tenant_id, service_ref) -> UUID | None``.
SERVICE_ACCOUNT: Final = "network_control.service_account"
LOGIN: Final = "login"
RADIUS_CHANGES: Final = (
    "network.access_projection.v2",
    "network.session_disconnect.v2",
)
#: The login's owner gives its password, once per request. Its entry's target is
#: ``(db, tenant_id, login_id, secret_version, projection_request_ref) -> str``.
LOGIN_SECRET: Final = "network_control.login_secret"
#: Where a login is signed in now. Its entry's target is
#: ``(db, tenant_id, username[, begun_before]) -> iterable of
#: (nas_address, session_ref)``; with a moment, only those begun by then.
RUNNING_SESSIONS: Final = "network_control.running_sessions"
_SESSION: Final = "login_session:"
TAKE_OVER: Final = sending.TAKE_OVER
#: Writing to an OLT is planned only: no connector writes.
OLT_CHANGE: Final = "olt.ont.change.v1"
#: The part of a device that customer values and device passwords belong to.
CONFIGURATION: Final = "configuration"
#: Task names at the ACS that change a device.
_ACS_CHANGES: Final = frozenset(
    (
        "setParameterValues",
        "addObject",
        "deleteObject",
        "reboot",
        "factoryReset",
        "download",
    )
)


#: A refusal a person can act on, in words; any other is kept as said.
REFUSALS = {
    "another_login": "another login holds this name until it is given back",
    "not_ours": "the name on the server belongs to another program",
    "also_elsewhere": "this login also works on another server",
    "other_servers_unsaid": "the connection doesn't say there is no other server",
    "differs": "the server holds something other than what is wished",
    "password_differs": "the server holds another password",
    "changed_by_others": "another program changed it on the server",
    "not_marked": "this login is not held on the server",
    "no_password_held": "the server holds no password to keep",
    "no_owner_table": "the server has no table of who writes a login",
    "tls_required": "the server is not reached over a checked encrypted line",
}


class DeviceError(ValueError):
    pass


class Carrier(Protocol):
    """The integrator, as this module needs it."""

    def served(self, db: Session, tenant_id: UUID) -> frozenset[str]:
        """What the organisation's connections can be asked."""
        ...

    def read(
        self,
        open_session: OpenSession,
        tenant_id: UUID,
        connection: str,
        capability_id: str,
        payload: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Ask the device. ``LookupError`` when no answer can be had."""
        ...

    def send(
        self,
        db: Session,
        tenant_id: UUID,
        connection: str,
        capability_id: str,
        operation: str,
        step_input: Mapping[str, Any],
        command_id: str,
        secrets: Mapping[str, str] | None = None,
    ) -> str:
        """Queue the change in ``db``'s transaction. ``ValueError`` when it
        can't be queued: then nothing is sent. ``secrets`` are kept sealed in
        the queue and opened only as they are sent."""
        ...

    def outcome(self, db: Session, tenant_id: UUID, operation_ref: str) -> str:
        """``waiting``, ``done``, ``refused``, ``not_sent`` or ``unknown``."""
        ...

    def why(self, db: Session, tenant_id: UUID, operation_ref: str) -> str:
        """Why it was refused or not sent: a short code or sentence, or ""."""
        ...

    def withdraw(self, db: Session, tenant_id: UUID, operation_ref: str) -> None:
        """Ask for a queued change to be taken back; ``outcome`` says whether
        it was."""
        ...


def _setting(db: Session, tenant_id: UUID, spec: Any) -> Any:
    return resolve_value(db, settings.NETWORK_DOMAIN, spec.key, tenant_id=tenant_id)


def _one(db: Session, tenant_id: UUID, model: Any, record_id: UUID) -> Any:
    row = db.scalar(
        select(model)
        .where(model.tenant_id == tenant_id, model.id == record_id)
        .with_for_update()
    )
    if row is None:
        raise DeviceError("record not found")
    return row


# ── devices and what they should be ─────────────────────────────────────────


def attach(
    db: Session,
    *,
    tenant_id: UUID,
    device_ref: str,
    device_type: str,
    connection: str,
    address: str | None = None,
    remote_ref: str | None = None,
) -> UUID:
    if device_type not in kinds.codes("attached"):
        raise DeviceError("a device is routeros, olt, acs or snmp")
    if kinds.of(device_type).needs_remote_ref and not remote_ref:
        raise DeviceError("a device behind the ACS needs its id there")
    row = _by_ref(db, tenant_id, device_ref)
    if row is None or not kinds.of(row.device_type).vacant:
        if row is not None and row.device_ref != device_ref.strip():
            raise DeviceError(
                f"a device record named {row.device_ref} is there already: "
                "capitals alone don't make another device"
            )
        row = DeviceAccess(
            id=uuid4(), tenant_id=tenant_id, device_ref=device_ref.strip()
        )
        db.add(row)
    row.device_type = device_type
    row.connection = connection.strip()
    row.address = (address or "").strip() or None
    row.remote_ref = (remote_ref or "").strip() or None
    if kinds.of(device_type).olt:
        row.writing = olt_writes.NOT_PROVEN
    db.flush()
    return row.id


#: How a ticked box arrives: from a page, a file or the API.
_TICKED: Final = frozenset(("true", "on", "yes", "1"))


def move(
    db: Session, *, tenant_id: UUID, access_id: UUID, changes: Mapping[str, Any]
) -> None:
    """Where or how a device is reached. Not while a change is unfinished; the
    sign-in mark sends nothing, so it is changed at any time."""
    changes = dict(changes)
    marks = {
        name: changes.pop(name)
        for name in ("takes_sign_ins", "gives_no_ipv6", "sign_in_address")
        if name in changes
    }
    if marks:
        held = _one(db, tenant_id, DeviceAccess, access_id)
        if "takes_sign_ins" in marks:
            said = str(marks["takes_sign_ins"] or "").strip()
            if said and said not in {one.value for one in SignIns}:
                raise DeviceError("takes sign-ins is yes, no or empty")
            held.takes_sign_ins = said or None
        if "gives_no_ipv6" in marks:
            held.gives_no_ipv6 = str(marks["gives_no_ipv6"]).lower() in _TICKED
        if "sign_in_address" in marks:
            held.sign_in_address = str(marks["sign_in_address"] or "").strip() or None
        db.flush()
        # a form sends every field: only what differs moves the device
        changes = {
            name: value
            for name, value in changes.items()
            if (str(value or "").strip() or None) != getattr(held, name, "")
        }
        if not changes:
            return
    if refused := sorted(set(changes) - {"connection", "address", "remote_ref"}):
        raise DeviceError(f"{refused} is not changed here")
    row = _one(db, tenant_id, DeviceAccess, access_id)
    if open_change(db, tenant_id, access_id) is not None:
        raise DeviceError("this device has a change that is not finished")
    if kinds.of(row.device_type).olt:
        row.send_chosen = False  # an OLT reached another way is opened again
    for name, value in changes.items():
        setattr(row, name, str(value or "").strip() or None)
    if not row.connection:
        raise DeviceError("name the connection")
    # what was seen came over the old road
    for part in db.scalars(
        select(DeviceSection).where(
            DeviceSection.tenant_id == tenant_id,
            DeviceSection.access_id == access_id,
        )
    ):
        part.seen = part.seen_at = part.difference = None
        part.look_asked = True
    db.flush()


def rename(
    db: Session,
    *,
    tenant_id: UUID,
    model: type,
    record_id: UUID,
    field: str,
    value: str,
) -> None:
    if not value.strip():
        raise DeviceError("say what it is called")
    row = _one(db, tenant_id, model, record_id)
    held = value.strip()[: getattr(model, field).type.length]
    if model is DeviceSecret and held != row.path:
        if kinds.of(
            _one(db, tenant_id, DeviceAccess, row.access_id).device_type
        ).router:
            row_field(held)
        row.sent = None  # another device value has not been sent there
    setattr(row, field, held)
    db.flush()


def listed_addresses(db: Session, tenant_id: UUID, connection: str) -> frozenset[str]:
    """The addresses a connection may reach: those of its recorded devices."""
    return frozenset(
        db.scalars(
            select(DeviceAccess.address).where(
                DeviceAccess.tenant_id == tenant_id,
                DeviceAccess.connection == connection,
                DeviceAccess.address.is_not(None),
            )
        )
    )


def _wished(row: DeviceSection) -> dict[str, Any]:
    """Empty: nothing is wished, the device was taken back."""
    return json.loads(row.wanted) if row.wanted else {}


def mark_of(row: DeviceSecret) -> str | None:
    """Which sealed value a secret holds now; never the value."""
    held = row.value_secret_sealed
    return None if held is None else hashlib.sha256(held.stored.encode()).hexdigest()


#: Why a sealed value is not sent by itself (``held_why``): only a new press
#: sends one. Kept from before (D-1430), refused, or given for another holder.
KEPT: Final = "kept"
REFUSED: Final = "refused"
HOLDER: Final = "holder"


def marks_of(change: DeviceChange) -> dict[str, str]:
    """Which sealed value of which place a change carries."""
    return json.loads(change.steps).get("marks", {})


def _another_holder(db: Session, access: DeviceAccess, change: DeviceChange) -> bool:
    """Asked just before sending: whether a value in the change may no longer
    go, being held or given for a holder the device no longer has."""
    other = False
    marks = marks_of(change)
    for row in _secrets(db, access.tenant_id, access.id):
        if row.path in marks and (
            row.held_why
            or (row.given_account and row.given_account != access.account_id)
        ):
            row.held_why = row.held_why or HOLDER
            other = True
    return other


def _not_taken(db: Session, change: DeviceChange, why: str) -> None:
    """A change with a customer's own value was refused, or never left: it is
    not tried again until somebody presses again."""
    marks = marks_of(change)
    for row in _secrets(db, change.tenant_id, change.access_id):
        if row.given_account is not None and marks.get(row.path) == mark_of(row):
            row.held_why = why


def _secrets(db: Session, tenant_id: UUID, access_id: UUID) -> list[DeviceSecret]:
    return list(
        db.scalars(
            select(DeviceSecret)
            .where(
                DeviceSecret.tenant_id == tenant_id,
                DeviceSecret.access_id == access_id,
            )
            .order_by(DeviceSecret.path)
        )
    )


def _effective(
    row: DeviceSection, secrets: list[DeviceSecret]
) -> tuple[dict[str, Any], list[DeviceSecret]]:
    """What is compared and sent openly, and the sealed values not yet taken.
    A sealed value of a path wins over an open one. A held value is no wish."""
    secrets = [s for s in secrets if not s.held_why]
    wanted = _wished(row)
    if row.section.startswith("router_row:") and "values" in wanted:
        mine = _row_secrets(row.section, secrets)
        return wanted, [s for s in mine if mark_of(s) != s.sent]
    if row.section != CONFIGURATION or not wanted:
        return wanted, []
    own = {s.path for s in secrets if s.value_secret_sealed is not None}
    held = {k: v for k, v in wanted["parameters"].items() if k not in own}
    unsent = [s for s in secrets if mark_of(s) not in (None, s.sent)]
    return {"parameters": held}, unsent


def _row_secrets(section: str, secrets: list[DeviceSecret]) -> list[DeviceSecret]:
    """The sealed values of one router row that are set."""
    return [
        s
        for s in secrets
        if s.path.rpartition(":")[0] == section and s.value_secret_sealed is not None
    ]


def _closed_to(access: DeviceAccess, section: str) -> bool:
    """While a device is not in service only the end of access from outside
    still reaches it: ending waits for nobody."""
    return access.custody is not Custody.OK and section != "remote_access"


def set_wanted(
    db: Session,
    *,
    tenant_id: UUID,
    access_id: UUID,
    section: str,
    wanted: Mapping[str, Any],
    writer: str,
    actor_ref: str,
    now: datetime,
    closing: bool = False,
) -> UUID:
    access = _one(db, tenant_id, DeviceAccess, access_id)
    if access.custody is not Custody.OK and not closing:
        raise DeviceError("this device is being cleared")
    part = section_of(section)
    if writer != part.writer:
        raise DeviceError(f"{section} is written by {part.writer} only")
    if part.device_type != access.device_type:
        raise DeviceError(f"{section} is no part of this device")
    part.check(wanted)
    others = db.scalars(
        select(DeviceSection).where(
            DeviceSection.tenant_id == tenant_id,
            DeviceSection.access_id == access_id,
            DeviceSection.section != section,
        )
    )
    mine = part.paths(wanted)
    for other in others:
        if not other.wanted:
            continue
        theirs = section_of(other.section).paths(_wished(other))
        if mine & theirs:
            raise DeviceError(f"already wished by {other.section}")
    row = db.scalar(
        select(DeviceSection)
        .where(
            DeviceSection.tenant_id == tenant_id,
            DeviceSection.access_id == access_id,
            DeviceSection.section == section,
        )
        .with_for_update()
    )
    if row is None:
        row = DeviceSection(
            id=uuid4(),
            tenant_id=tenant_id,
            access_id=access_id,
            section=section,
            writer=writer,
        )
        db.add(row)
    said = json.dumps(dict(wanted), sort_keys=True)
    if row.wanted == said:
        return row.id
    # what was planned from the old wish is never sent
    for change in db.scalars(
        select(DeviceChange)
        .where(
            DeviceChange.tenant_id == tenant_id,
            DeviceChange.section_id == row.id,
            DeviceChange.state.in_((ChangeStatus.APPROVAL, ChangeStatus.APPROVED)),
        )
        .with_for_update()
    ):
        move_change(change, ChangeStatus.CANCELLED, reasons.said("wish_changed"))
    row.wanted = said
    row.wanted_by = actor_ref
    row.wanted_at = now
    row.held_at = None
    # what was seen answers the old wish: look again
    row.seen = None
    row.seen_at = None
    row.difference = None
    row.look_asked = True
    db.flush()
    return row.id


def _limits_of(db: Session, tenant_id: UUID, service_kind: str) -> dict[str, str]:
    """What the kind's profile adds to a login, by the server contract's keys."""
    row = db.scalar(
        select(SignInProfile).where(
            SignInProfile.tenant_id == tenant_id,
            SignInProfile.service_kind == service_kind,
            SignInProfile.is_active.is_(True),
        )
    )
    if row is None:
        return {}
    said = {
        "idle_timeout_seconds": row.idle_timeout_seconds,
        "simultaneous_use": row.simultaneous_use,
        "profile_group": row.server_group,
    }
    return {key: str(value) for key, value in said.items() if value}


def want_login(
    db: Session,
    *,
    tenant_id: UUID,
    login_id: UUID,
    username: str,
    secret_version: int,
    on: bool,
    service_kind: str,
    decision_ref: str,
    actor_ref: str,
    now: datetime,
    attributes: Mapping[str, str | Sequence[str]] | None = None,
    unpaid: bool = False,
) -> str:
    """What the sign-in server should hold for one router login, as the owner of
    services decided it. Answers why it is not there yet.

    ``attributes``, by the server contract's keys: ``rate_limit``
    ("<up>k/<down>k"; without it the login is not sent as on),
    ``framed_ipv4_address``, ``delegated_ipv6_prefix``, and ``framed_route``,
    a list of "<block> <metric>". ``unpaid``: it is off
    because a payment is missing."""
    ref = f"login:{login_id}"
    access = _by_ref(db, tenant_id, ref)
    if access is None:
        access = DeviceAccess(
            id=uuid4(), tenant_id=tenant_id, device_ref=ref, device_type="radius"
        )
        db.add(access)
    # one that was sent stays where it is until it is moved
    if not _was_sent(db, access):
        access.connection = str(
            _setting(db, tenant_id, settings.LOGIN_CONNECTION)
        ).strip()
    db.flush()

    def said_of(spec: Any) -> bool:
        kinds = str(_setting(db, tenant_id, spec)).split(",")
        return service_kind in {kind.strip() for kind in kinds}

    end_session = said_of(settings.LOGIN_END_SESSION_KINDS)
    restart = said_of(settings.LOGIN_RESTART_SESSION_KINDS)
    # the login changed hands and whoever is signed in is still to be ended
    before_wish = _login_wish(db, tenant_id, access.id)
    handed = {name: before_wish[name] for name in _HANDED if name in before_wish}
    off: dict[str, Any] = {}
    if unpaid and not on:
        off, why = _unpaid_form(
            db, tenant_id, str(login_id), _routers_why(db, tenant_id, now)
        )
        access.message_page_said = why[:200]
        off["unpaid"] = True
    else:
        access.message_page_said = None
    # what the login's own decision says wins over its kind's profile
    attributes = {
        **_limits_of(db, tenant_id, service_kind),
        **(attributes or {}),
    }
    section_id = set_wanted(
        db,
        tenant_id=tenant_id,
        access_id=access.id,
        section=LOGIN,
        wanted={
            # the organisation is in it: the password is asked for without one
            "login_id": f"{tenant_id}:{login_id}",
            "username": username,
            "secret_version": secret_version,
            "on": on,
            "end_session": end_session,
            "decision_ref": decision_ref,
            **({"restart_session": True} if restart else {}),
            **handed,
            "attributes": {
                k: v if isinstance(v, str) else [str(item) for item in v]
                for k, v in attributes.items()
                if v
            },
            **off,
        },
        writer="network_control",
        actor_ref=actor_ref,
        now=now,
    )
    if off:
        try:
            allowed = sending.unpaid_allowed(db, tenant_id, access.connection)
        except sending.ChargingUnknown:
            allowed = False  # held, and said as unknown; asked again later
        if not allowed:
            _one(db, tenant_id, DeviceSection, section_id).held_at = now
            db.flush()
    if access.moved_from:
        _mirror(db, access, now)
    if on:
        _forget_session_ends(db, tenant_id, access.id)
    elif end_session and _refused_there(db, tenant_id, section_id):
        # a session found later; a new refusal ends them once it is accepted
        _end_running(db, tenant_id, access.id, username, actor_ref, now, stays_off=True)
    return login_waits(db, tenant_id=tenant_id, login_id=login_id)


_OLD: Final = "former_login:"


def _was_sent(db: Session, access: DeviceAccess) -> bool:
    return access.adopted_at is not None or bool(
        db.scalar(
            select(DeviceChange.id)
            .where(
                DeviceChange.tenant_id == access.tenant_id,
                DeviceChange.access_id == access.id,
                DeviceChange.sent_at.is_not(None),
            )
            .limit(1)
        )
    )


def _login_part(db: Session, access: DeviceAccess) -> DeviceSection | None:
    return next(
        (
            part
            for part in _sections(db, access.tenant_id, access.id)
            if part.section == LOGIN and part.wanted
        ),
        None,
    )


def _old_of(db: Session, access: DeviceAccess) -> DeviceAccess | None:
    login_id = access.device_ref.partition(":")[2]
    return _by_ref(db, access.tenant_id, f"{_OLD}{login_id}")


def _mirror(db: Session, access: DeviceAccess, now: datetime) -> None:
    """What the server a login is moving from should hold: the same as the new
    one until the new one has confirmed, then a refusal."""
    old, part = _old_of(db, access), _login_part(db, access)
    if old is None or part is None:
        return
    said = json.loads(part.wanted)
    valid = _page_valid(db, access.tenant_id)
    # routers still asking the old server would be refused there: wait
    if part.applied is not None and not message_page.missing_routers(
        db, access.tenant_id, str(access.moved_from), access.connection, now - valid
    ):
        kept = ("login_id", "username", "secret_version", "decision_ref")
        said = {name: said[name] for name in kept}
        said |= {"on": False, "end_session": False, "off_as": "refuse"}
        # only the refusal that ends the move is not counted as harm
        said["moved"] = True
    set_wanted(
        db,
        tenant_id=access.tenant_id,
        access_id=old.id,
        section=LOGIN,
        wanted=said,
        writer="network_control",
        actor_ref="network_control",
        now=now,
    )


def _moved_on(db: Session, access: DeviceAccess, now: datetime) -> None:
    """A server confirmed. The new one: the old is told to refuse. The move is
    over only once the new one holds the login and the old one the final
    refusal: the one wished for that end, not one the login happened to hold
    while it was off, with nothing still on its way to it."""
    moved: DeviceAccess | None = access
    if access.device_ref.startswith(_OLD):
        ref = f"login:{access.device_ref.removeprefix(_OLD)}"
        moved = _by_ref(db, access.tenant_id, ref)
    elif access.moved_from:
        _mirror(db, access, now)
    if moved is None or not moved.moved_from:
        return
    old, part = _old_of(db, moved), _login_part(db, moved)
    held = None if old is None else _login_part(db, old)
    if part is None or part.applied is None or held is None or held.applied is None:
        return
    said = json.loads(held.applied)
    refused = (
        json.loads(held.wanted).get("moved") is True
        and said.get("on") is False
        and said.get("off_as") != message_page.PAGE
    )
    if refused and open_change(db, access.tenant_id, held.access_id) is None:
        moved.moved_from = None
        db.flush()


def moves_on(db: Session, tenant_id: UUID) -> bool:
    return bool(_setting(db, tenant_id, settings.LOGIN_MOVES_ON))


def move_waits(db: Session, tenant_id: UUID, now: datetime) -> str:
    """Why logins can't be moved now, or ""."""
    target = str(_setting(db, tenant_id, settings.LOGIN_CONNECTION)).strip()
    oldest = now - _page_valid(db, tenant_id)
    for source in sorted({a.connection for a in logins_elsewhere(db, tenant_id)}):
        why = message_page.missing_routers(db, tenant_id, source, target, oldest)
        if why:
            return why
    return ""


def move_connections(db: Session, tenant_id: UUID) -> set[str]:
    """The servers whose router lists a move depends on."""
    if not moves_on(db, tenant_id):
        return set()
    waiting = db.execute(
        select(DeviceAccess.connection, DeviceAccess.moved_from).where(
            DeviceAccess.tenant_id == tenant_id,
            DeviceAccess.moved_from.is_not(None),
        )
    )
    found = {name for pair in waiting for name in pair}
    elsewhere = {a.connection for a in logins_elsewhere(db, tenant_id)}
    if elsewhere:
        target = str(_setting(db, tenant_id, settings.LOGIN_CONNECTION)).strip()
        found |= elsewhere | {target}
    return found - {"", None}


def move_on(db: Session, tenant_id: UUID, now: datetime) -> None:
    """A move finishes by itself, not at a later change of its login."""
    for access in db.scalars(
        select(DeviceAccess)
        .where(
            DeviceAccess.tenant_id == tenant_id, DeviceAccess.moved_from.is_not(None)
        )
        .order_by(DeviceAccess.device_ref)
        .with_for_update()
    ).all():
        _moved_on(db, access, now)


def logins_elsewhere(db: Session, tenant_id: UUID) -> list[DeviceAccess]:
    """Logins on another sign-in server than new ones, not already moving."""
    target = str(_setting(db, tenant_id, settings.LOGIN_CONNECTION)).strip()
    if not target:
        return []
    return list(
        db.scalars(
            select(DeviceAccess)
            .where(
                DeviceAccess.tenant_id == tenant_id,
                DeviceAccess.device_type.in_(kinds.codes("sign_in")),
                DeviceAccess.device_ref.startswith("login:"),
                DeviceAccess.connection != target,
                DeviceAccess.moved_from.is_(None),
            )
            .order_by(DeviceAccess.device_ref)
        )
    )


def logins_staying(db: Session, tenant_id: UUID, connection: str) -> tuple[int, int]:
    """What a move of every login to ``connection`` leaves as it is: the logins
    already on it, and those already on their way somewhere."""
    rows = db.execute(
        select(DeviceAccess.connection, DeviceAccess.moved_from).where(
            DeviceAccess.tenant_id == tenant_id,
            DeviceAccess.device_type.in_(kinds.codes("sign_in")),
            DeviceAccess.device_ref.startswith("login:"),
        )
    ).all()
    here = sum(1 for on, moving in rows if on == connection and moving is None)
    return here, sum(1 for _, moving in rows if moving is not None)


def move_logins(
    db: Session,
    tenant_id: UUID,
    now: datetime,
    *,
    run: LoginMove | None = None,
    back: Sequence[DeviceAccess] | None = None,
) -> int:
    """One step of the move: each is written to the new server first; the old
    one keeps what it holds until the new one has confirmed. ``run`` marks what
    it takes; ``back`` takes these to where each was before."""
    target = str(_setting(db, tenant_id, settings.LOGIN_CONNECTION)).strip()
    step = int(_setting(db, tenant_id, settings.CHANGES_PER_RUN))
    moved = 0
    for found in logins_elsewhere(db, tenant_id) if back is None else back:
        if moved >= step:
            break
        access = _locked(db, DeviceAccess, found.id)
        if open_change(db, tenant_id, access.id) is not None:
            continue  # a change on its way ends first
        if back is not None:
            target = str(access.moved_home)
        elif run is not None:
            access.move_id, access.moved_home = run.id, access.connection
        part = _login_part(db, access)
        if part is None or not _was_sent(db, access):
            access.connection = target
            db.flush()
            moved += 1
            continue
        old = _old_of(db, access)
        if old is None:
            old = DeviceAccess(
                id=uuid4(),
                tenant_id=tenant_id,
                device_ref=f"{_OLD}{access.device_ref.partition(':')[2]}",
                device_type=sending.SIGN_IN,
            )
            db.add(old)
        old.connection = access.connection
        old.adopted_at = access.adopted_at or now
        old.send_chosen = access.send_chosen
        db.flush()
        set_wanted(
            db,
            tenant_id=tenant_id,
            access_id=old.id,
            section=LOGIN,
            wanted=json.loads(part.wanted),
            writer="network_control",
            actor_ref="network_control",
            now=now,
        )
        held = _login_part(db, old)
        held.applied, held.difference = part.applied, "" if part.applied else None
        held.held_at = part.held_at
        access.moved_from = access.connection
        access.connection = target
        access.adopted_at = None
        part.applied = part.difference = part.seen = part.seen_at = None
        part.look_asked = True
        db.flush()
        moved += 1
    return moved


#: States of a move that the sending run still works on.
_RUNNING: Final = ("moving", "turning_back")


def running_move(db: Session, tenant_id: UUID) -> LoginMove | None:
    return db.scalar(
        select(LoginMove)
        .where(LoginMove.tenant_id == tenant_id, LoginMove.state.in_(_RUNNING))
        .with_for_update()
    )


def start_move(
    db: Session, tenant_id: UUID, *, to: str, actor_ref: str, now: datetime
) -> LoginMove:
    """Every login to this server, a group at each run. It is the server new
    logins go to, moving is switched on and its routers are listed."""
    target = str(_setting(db, tenant_id, settings.LOGIN_CONNECTION)).strip()
    if to != target or not moves_on(db, tenant_id):
        raise DeviceError("logins move to the server of new ones, when switched on")
    if move_waits(db, tenant_id, now):
        raise DeviceError("the new server does not list the routers yet")
    if running_move(db, tenant_id) is not None:
        raise DeviceError("a move is under way")
    if not logins_elsewhere(db, tenant_id):
        raise DeviceError("no login is elsewhere")
    run = LoginMove(
        id=uuid4(),
        tenant_id=tenant_id,
        to_connection=to,
        state="moving",
        started_by=actor_ref[:200],
        started_at=now,
    )
    try:  # two presses at once: neither saw the other, the index lets one in
        with conflict_savepoint(db):
            db.add(run)
            db.flush()
    except IntegrityError:
        raise DeviceError("a move is under way") from None
    return run


def _not_back(db: Session, run: LoginMove) -> list[DeviceAccess]:
    return list(
        db.scalars(
            select(DeviceAccess)
            .where(
                DeviceAccess.tenant_id == run.tenant_id,
                DeviceAccess.move_id == run.id,
                DeviceAccess.connection != DeviceAccess.moved_home,
            )
            .order_by(DeviceAccess.device_ref)
        )
    )


def _on_their_way(db: Session, run: LoginMove) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(DeviceAccess)
            .where(
                DeviceAccess.tenant_id == run.tenant_id,
                DeviceAccess.move_id == run.id,
                DeviceAccess.moved_from.is_not(None),
            )
        )
        or 0
    )


def not_yet_there(db: Session, run: LoginMove) -> int:
    """Logins the move still has to take or to see confirmed."""
    if run.state in ("turning_back", "return_stopped"):
        waiting = [a for a in _not_back(db, run) if a.moved_from is None]
    elif run.state in ("moving", "stopped"):
        waiting = logins_elsewhere(db, run.tenant_id)
    else:
        waiting = []
    return len(waiting) + _on_their_way(db, run)


def move_blocked(db: Session, run: LoginMove, now: datetime) -> str:
    """What a running move waits for, or "": the job waits by this, and the
    page says it."""
    if run.state not in _RUNNING:
        return ""
    if not moves_on(db, run.tenant_id):
        return "Moving logins is switched off in the settings"
    if run.state == "moving":
        target = str(_setting(db, run.tenant_id, settings.LOGIN_CONNECTION)).strip()
        if run.to_connection != target:
            return "New logins go to another server now"
        return move_waits(db, run.tenant_id, now)
    oldest = now - _page_valid(db, run.tenant_id)
    back = [a for a in _not_back(db, run) if a.moved_from is None]
    for source, home in sorted({(a.connection, a.moved_home) for a in back}):
        if why := message_page.missing_routers(db, run.tenant_id, source, home, oldest):
            return why
    return ""


#: The step that ends a move, by the status it arrives in.
_ARRIVALS = {"done": "finish_move", "turned_back": "finish_turn"}


def _finish(db: Session, run: LoginMove, state: str, now: datetime) -> None:
    """The job's own declared step: a move that has arrived is over."""
    # here, not at the top: the manifest imports this module
    from dotmac_network_control.manifest import module

    with acting(db, module, LoginMove, _ARRIVALS[state], cause="arrived"):
        run.state, run.ended_at = state, now


def step_move(db: Session, tenant_id: UUID, now: datetime) -> int:
    """One run's group of the move under way. Switched off, or routers not
    listed at where logins are to go, it waits."""
    if not moves_on(db, tenant_id):
        return 0
    run = running_move(db, tenant_id)
    if run is None or move_blocked(db, run, now):
        return 0
    if run.state == "moving":
        moved = move_logins(db, tenant_id, now, run=run)
        if not logins_elsewhere(db, tenant_id) and not _on_their_way(db, run):
            _finish(db, run, "done", now)
    else:
        back = [a for a in _not_back(db, run) if a.moved_from is None]
        moved = move_logins(db, tenant_id, now, back=back)
        if not _not_back(db, run) and not _on_their_way(db, run):
            _finish(db, run, "turned_back", now)
    db.flush()
    return moved


#: Why a change ends when a sign-in server is replaced.
_REPLACED: Final = ("server_gone", "server_new")


def _end_unanswered(
    db: Session, carrier: Any, tenant_id: UUID, access_id: UUID, why: str
) -> None:
    """Every open change of a login ends now, as not sent: what waits is asked
    back, and its answer is never booked on the server that takes its place.
    Its wish is planned again. None of it counts against that server. What was
    handed over says so: it may have been carried out."""
    for change in db.scalars(
        select(DeviceChange)
        .where(
            DeviceChange.tenant_id == tenant_id,
            DeviceChange.access_id == access_id,
            DeviceChange.state.in_(OPEN_STATES),
        )
        .with_for_update()
    ):
        asked = change.state in (ChangeStatus.WAITING, ChangeStatus.UNKNOWN)
        if asked and carrier is not None and change.operation_ref:
            carrier.withdraw(db, tenant_id, str(change.operation_ref))
        move_change(
            change,
            ChangeStatus.NOT_SENT,
            reasons.said("replaced_after_handover" if asked else why),
        )


def _only_off(applied: str | None) -> str | None:
    """What stays known of what a server held, when another takes its place:
    only that the login was off, and how, so that sending it off again is no
    harm. Anything else is unknown."""
    held = json.loads(applied) if applied else {}
    if held.get("on") is not False:
        return None
    return json.dumps({k: held[k] for k in ("on", "off_as", "page") if k in held})


def _forget_server(part: DeviceSection) -> None:
    part.applied = _only_off(part.applied)
    part.difference = part.seen = part.seen_at = None
    part.look_asked = True


def replaced_count(
    db: Session, tenant_id: UUID, connection: str, *, moving_away: bool
) -> tuple[int, int]:
    """How many logins a replaced server's press touches, and the fewest runs
    that can send them."""
    logins = db.scalar(
        select(func.count())
        .select_from(DeviceAccess)
        .where(
            DeviceAccess.tenant_id == tenant_id,
            DeviceAccess.device_type.in_(kinds.codes("sign_in")),
            DeviceAccess.device_ref.startswith("login:"),
            (DeviceAccess.connection == connection)
            | (DeviceAccess.moved_from == connection)
            if moving_away
            else DeviceAccess.connection == connection,
        )
    )
    return logins or 0, -(-(logins or 0) // BATCH)


def send_again(db: Session, tenant_id: UUID, connection: str, carrier: Any) -> int:
    """The server behind a connection is new and empty: what it accepted before
    counts for nothing. Each login is planned again, as many at a time, and with
    the same approval and harm limits, as any change."""
    again = 0
    for access in db.scalars(
        select(DeviceAccess)
        .where(
            DeviceAccess.tenant_id == tenant_id,
            DeviceAccess.connection == connection,
            DeviceAccess.device_type.in_(kinds.codes("sign_in")),
        )
        .order_by(DeviceAccess.device_ref)
        .with_for_update()
    ).all():
        part = _login_part(db, access)
        if part is None:
            continue
        _end_unanswered(db, carrier, tenant_id, access.id, "server_new")
        _forget_server(part)
        again += 1
    db.flush()
    return again


def _drop_old(db: Session, carrier: Any, access: DeviceAccess) -> None:
    """The former record of a moving login holds nothing and sends nothing."""
    if (old := _old_of(db, access)) is not None:
        _end_unanswered(db, carrier, access.tenant_id, old.id, "server_gone")
        _clear_wishes(db, access.tenant_id, old.id)


def server_gone(db: Session, tenant_id: UUID, connection: str, carrier: Any) -> int:
    """A person says a server is gone: nothing waits for it any more. Its moves
    end unconfirmed and its remaining logins go to the server of new ones. If it
    ever comes back it still lets in whom it held."""
    target = str(_setting(db, tenant_id, settings.LOGIN_CONNECTION)).strip()
    if not target or target == connection:
        raise DeviceError("choose another server for new logins first")
    done = 0
    logins = db.scalars(
        select(DeviceAccess)
        .where(
            DeviceAccess.tenant_id == tenant_id,
            DeviceAccess.device_type.in_(kinds.codes("sign_in")),
            DeviceAccess.device_ref.startswith("login:"),
            (DeviceAccess.connection == connection)
            | (DeviceAccess.moved_from == connection),
        )
        .order_by(DeviceAccess.device_ref)
        .with_for_update()
    ).all()
    for access in logins:
        part = _login_part(db, access)
        if access.moved_from == connection:
            # moving away from the dead one: what it held says who was off
            old = _old_of(db, access)
            held = None if old is None else _login_part(db, old)
            if part is not None and part.applied is None and held is not None:
                part.applied = _only_off(held.applied)
            _drop_old(db, carrier, access)
            access.moved_from = None
        else:
            _end_unanswered(db, carrier, tenant_id, access.id, "server_gone")
            if part is not None:
                _forget_server(part)
            # going back to where it came from: nobody is left to refuse it
            # there. Come from a third, living server, that one still is.
            if access.moved_from == target:
                _drop_old(db, carrier, access)
                access.moved_from = None
            access.connection, access.adopted_at = target, None
        done += 1
    db.flush()
    return done


def _refused_there(db: Session, tenant_id: UUID, section_id: UUID) -> bool:
    """The sign-in server already holds the login refused, not on a page."""
    section = _one(db, tenant_id, DeviceSection, section_id)
    held = json.loads(section.applied or "{}")
    return held.get("on") is False and held.get("off_as") != message_page.PAGE


def take_over(db: Session, *, tenant_id: UUID, access_id: UUID, now: datetime) -> UUID:
    """A person adopts a login another program made: the server is read, and
    marked as Starter's only where its rows already are as wished. No row is
    written."""
    access = _one(db, tenant_id, DeviceAccess, access_id)
    section = next(
        (
            part
            for part in _sections(db, tenant_id, access_id)
            if part.section == LOGIN and part.wanted
        ),
        None,
    )
    if not kinds.of(access.device_type).sign_in or section is None:
        raise DeviceError("nothing is wished for this login")
    if why := sending.why_not(db, access, section, take_over=True):
        raise DeviceError(why)
    record_seen(db, tenant_id=tenant_id, section_id=section.id, answer={}, now=now)
    change_id = plan_change(
        db,
        tenant_id=tenant_id,
        section_id=section.id,
        requested_by="take_over",
        now=now,
    )
    change = _one(db, tenant_id, DeviceChange, change_id)
    said = json.loads(change.steps)
    said["operation"] = said["input"]["operation"] = TAKE_OVER
    change.steps = json.dumps(said, sort_keys=True)
    change.harm = ""
    db.flush()
    return change_id


def _name_taken_over(db: Session, tenant_id: UUID, section_id: UUID) -> str | None:
    """The name a login had when it was last taken over, if it was since it was
    last given back."""
    for steps in db.scalars(
        select(DeviceChange.steps)
        .where(
            DeviceChange.tenant_id == tenant_id,
            DeviceChange.section_id == section_id,
            DeviceChange.state == ChangeStatus.DONE,
        )
        .order_by(DeviceChange.sent_at.desc())
    ):
        said = json.loads(steps)
        if said.get("operation") == sending.GIVE_BACK:
            return None
        if said.get("operation") == TAKE_OVER:
            return (said.get("accepts") or {}).get("username")
    return None


def give_back(db: Session, *, tenant_id: UUID, access_id: UUID, now: datetime) -> UUID:
    """A person returns a login to the other program: our mark comes off the
    server, no row is written, and nothing more is sent to it."""
    access = _one(db, tenant_id, DeviceAccess, access_id)
    section = next(
        (
            part
            for part in _sections(db, tenant_id, access_id)
            if part.section == LOGIN and part.wanted
        ),
        None,
    )
    if access.adopted_at is None or section is None:
        raise DeviceError("this login is not held here")
    found = sending.policy(db, tenant_id, access.connection)
    if found is None or found.only_writer:
        raise DeviceError("no other program writes this server")
    if open_change(db, tenant_id, access_id) is not None:
        raise DeviceError("this login has a change that is not finished")
    held = json.loads(section.applied).get("username") if section.applied else None
    before = _name_taken_over(db, tenant_id, section.id)
    if before and held and before != held:
        # the other program would write the old name again
        raise DeviceError(
            "renamed here since it was taken over: give it its old name back first"
        )
    record_seen(db, tenant_id=tenant_id, section_id=section.id, answer={}, now=now)
    change_id = plan_change(
        db,
        tenant_id=tenant_id,
        section_id=section.id,
        requested_by="give_back",
        now=now,
    )
    change = _one(db, tenant_id, DeviceChange, change_id)
    said = json.loads(change.steps)
    said["operation"] = said["input"]["operation"] = sending.GIVE_BACK
    if held:
        # the name the server holds, though another may be wished by now
        said["input"]["username"] = held
        said["input"].pop("previous_username", None)
    change.steps = json.dumps(said, sort_keys=True)
    change.harm = ""
    access.send_chosen = False
    db.flush()
    return change_id


def _page_valid(db: Session, tenant_id: UUID) -> timedelta:
    return timedelta(
        hours=int(_setting(db, tenant_id, settings.MESSAGE_PAGE_READY_HOURS))
    )


def _sign_in_connections(db: Session, tenant_id: UUID) -> set[str]:
    """The sign-in servers in use: the one for new logins and every login's."""
    used = set(
        db.scalars(
            select(DeviceAccess.connection)
            .where(
                DeviceAccess.tenant_id == tenant_id,
                DeviceAccess.device_type.in_(kinds.codes("sign_in")),
            )
            .distinct()
        )
    )
    used.add(str(_setting(db, tenant_id, settings.LOGIN_CONNECTION)).strip())
    return used - {""}


def _seen_since(db: Session, tenant_id: UUID, now: datetime) -> datetime:
    days = int(_setting(db, tenant_id, settings.MESSAGE_PAGE_SEEN_DAYS))
    return now - timedelta(days=max(days, 1))


def _routers_why(db: Session, tenant_id: UUID, now: datetime) -> Callable[[], str]:
    """Asked at most once, however many logins are decided."""
    said: list[str] = []

    def why() -> str:
        if not said:
            said.append(
                message_page.router_why(
                    db,
                    tenant_id,
                    listed=str(
                        _setting(db, tenant_id, settings.MESSAGE_PAGE_LIST)
                    ).strip(),
                    connections=_sign_in_connections(db, tenant_id),
                    valid=_page_valid(db, tenant_id),
                    since=_seen_since(db, tenant_id, now),
                    now=now,
                )
            )
        return said[0]

    return why


def _unpaid_form(
    db: Session, tenant_id: UUID, login_id: str, routers: Callable[[], str]
) -> tuple[dict[str, Any], str]:
    """How a login that hasn't paid is switched off, and why that way. The page
    goes with the list the routers are checked for and a speed; without
    either it is a refusal."""
    form, why = message_page.decide(
        db,
        tenant_id=tenant_id,
        login_id=login_id,
        company=str(_setting(db, tenant_id, settings.NONPAYMENT_FORM)).strip(),
        routers=routers,
    )
    if form != message_page.PAGE:
        return {"off_as": form}, why
    listed = str(_setting(db, tenant_id, settings.MESSAGE_PAGE_LIST)).strip()
    speed = str(_setting(db, tenant_id, settings.MESSAGE_PAGE_SPEED)).strip()
    page = {"address_list": listed, "rate_limit": speed}
    if not listed or speed_of({"attributes": page}) is None:
        return {"off_as": message_page.REFUSE}, "the list or speed setting is empty"
    return {"off_as": form, "page": page}, why


def on_message_page(db: Session, tenant_id: UUID) -> int:
    """How many logins are wished on the message page."""
    return int(
        db.scalar(
            select(func.count())
            .select_from(DeviceSection)
            .where(
                DeviceSection.tenant_id == tenant_id,
                DeviceSection.section == LOGIN,
                DeviceSection.wanted.contains(f'"off_as": "{message_page.PAGE}"'),
            )
        )
        or 0
    )


def decide_message_page(db: Session, tenant_id: UUID, now: datetime) -> int:
    """Asks again for every login switched off for non-payment: a router that
    is no longer ready means the ordinary refusal, and ready again the page."""
    rows = db.execute(
        select(DeviceSection.id, DeviceSection.access_id).where(
            DeviceSection.tenant_id == tenant_id,
            DeviceSection.section == LOGIN,
            DeviceSection.wanted.contains('"unpaid": true'),
        )
    ).all()
    changed = 0
    routers = _routers_why(db, tenant_id, now)
    for section_id, access_id in rows:
        if changed >= BATCH:
            break  # the rest at the next run: nobody waits long on a lock
        # read again under lock, in the order the other roads take them: a
        # payment saved meanwhile is never overwritten
        section = _locked(db, DeviceSection, section_id)
        access = _locked(db, DeviceAccess, access_id)
        wanted = json.loads(section.wanted or "{}")
        if access.device_ref.startswith(_OLD):
            continue  # it follows the login it was moved from
        if not wanted.get("unpaid") or wanted["on"]:
            continue
        if wanted.get("off_as") == "remove":
            continue
        login_id = access.device_ref.partition(":")[2]
        off, why = _unpaid_form(db, tenant_id, login_id, routers)
        access.message_page_said = why[:200]
        # "remove" takes only those who are on the page: they would stay there
        if off["off_as"] == "remove" and wanted.get("off_as") != message_page.PAGE:
            continue
        if off["off_as"] == wanted.get("off_as") and off.get("page") == wanted.get(
            "page"
        ):
            continue
        again = {k: v for k, v in wanted.items() if k != "page"} | off
        # a session on the page holds its list until it is ended
        again["end_session"] = True
        held = section.held_at
        try:
            set_wanted(
                db,
                tenant_id=tenant_id,
                access_id=access.id,
                section=LOGIN,
                wanted=again,
                writer="network_control",
                actor_ref="network_control",
                now=now,
            )
        except (DeviceError, SectionError):
            # one login that can't be re-wished never stops the others
            _LOG.exception("message page not decided again: %s", access.id)
            continue
        # still not decided afresh: what was held stays held
        section.held_at = held
        db.flush()
        if access.moved_from:
            _mirror(db, access, now)
        changed += 1
    return changed


def _locked(db: Session, model: type, record_id: UUID) -> Any:
    return db.scalar(
        select(model)
        .where(model.id == record_id)  # type: ignore[attr-defined]
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _end_refused_sessions(
    db: Session,
    tenant_id: UUID,
    section: DeviceSection,
    accepts: Mapping[str, Any],
    now: datetime,
) -> None:
    """The server took a refusal, or another list, for a login that is off:
    only now does a running session end, so that signing in again meets it.
    A session on the message page lasts until it is ended, whatever was asked."""
    wanted = json.loads(section.wanted or "{}")
    if wanted.get("on"):
        return  # paid or switched on meanwhile
    before = json.loads(section.applied or "{}")
    from_page = not before.get("on", True) and before.get("off_as") == message_page.PAGE
    if from_page:
        if accepts.get("off_as") == message_page.PAGE and accepts.get(
            "page"
        ) == before.get("page"):
            return
    elif not wanted.get("end_session"):
        return
    _forget_session_ends(db, tenant_id, section.access_id)
    _end_running(
        db,
        tenant_id,
        section.access_id,
        accepts["username"],
        "network_control",
        now,
        stays_off=True,
    )


def _restart_running(
    db: Session,
    tenant_id: UUID,
    section: DeviceSection,
    accepts: Mapping[str, Any],
    now: datetime,
) -> None:
    """The server took another speed or address: a login connected now is
    ended, so that it comes back with it. Only for the kinds whose sessions are
    ended at all."""
    wanted = json.loads(section.wanted or "{}")
    before = json.loads(section.applied or "{}")
    # from the message page: the session has to end for the customer to be on
    paid = not before.get("on", True) and before.get("off_as") == "message_page"
    if not paid and (
        not wanted.get("restart_session")
        or "attributes" not in before
        or before.get("attributes") == accepts.get("attributes")
    ):
        return
    _forget_session_ends(db, tenant_id, section.access_id)
    _end_running(
        db,
        tenant_id,
        section.access_id,
        accepts["username"],
        "network_control",
        now,
        restore=paid,
    )


def _end_running(
    db: Session,
    tenant_id: UUID,
    access_id: UUID,
    username: str,
    actor_ref: str,
    now: datetime,
    *,
    restore: bool = False,
    stays_off: bool = False,
    handed_over: bool = False,
    begun_before: datetime | None = None,
) -> None:
    for nas_address, session_ref in _running(db, tenant_id, username, begun_before):
        set_wanted(
            db,
            tenant_id=tenant_id,
            access_id=access_id,
            # two servers may use one number
            section=f"{_SESSION}{nas_address}/{session_ref}"[:160],
            wanted={
                "username": username,
                "nas_address": nas_address,
                "session_ref": session_ref,
                **({"restore": True} if restore else {}),
                **({"stays_off": True} if stays_off else {}),
                **({"handed_over": True} if handed_over else {}),
            },
            writer="network_control",
            actor_ref=actor_ref,
            now=now,
        )


#: On a login's wish after it changed hands: the password version waited for,
#: then the moment the server took it, until the sessions were asked once more.
_HANDED: Final = ("changed_hands", "changed_taken")


def _login_wish(db: Session, tenant_id: UUID, access_id: UUID) -> dict[str, Any]:
    return next(
        (
            json.loads(part.wanted)
            for part in _sections(db, tenant_id, access_id)
            if part.section == LOGIN and part.wanted
        ),
        {},
    )


def changed_hands(
    db: Session, tenant_id: UUID, login_id: UUID, secret_version: int
) -> None:
    """The login went to another customer. Marked on its own wish, and kept by
    every later one: whoever is signed in is ended once the server has accepted
    the password of ``secret_version`` or a later one, or a refusal. Nothing is
    ended before: the former holder could only sign in again."""
    access = _by_ref(db, tenant_id, f"login:{login_id}")
    if access is None:
        return  # never wished for on any server
    for part in _sections(db, tenant_id, access.id):
        if part.section == LOGIN and part.wanted:
            wanted = json.loads(part.wanted)
            wanted["changed_hands"] = secret_version
            # not set_wanted: nothing to send has changed
            part.wanted = json.dumps(wanted, sort_keys=True)
    db.flush()


def ends_itself(db: Session, tenant_id: UUID, login_id: UUID) -> bool:
    """Whether what is signed in on this login now can be ended from here: the
    new password can get to its server, somebody says who is signed in, and the
    end may be sent there. A login never wished for is on no server of ours."""
    access = _by_ref(db, tenant_id, f"login:{login_id}")
    if access is None:
        return True
    try:
        if not active_contributions(RUNNING_SESSIONS):
            return False
    except ContributionError:
        return False
    wanted = _login_wish(db, tenant_id, access.id)
    # without a speed a login is never sent as on: the old password stays
    if wanted.get("on") and not wanted.get("attributes", {}).get("rate_limit"):
        return False
    return sending.sends_ends(db, tenant_id, access)


def _end_former(
    db: Session,
    tenant_id: UUID,
    section: DeviceSection,
    accepts: Mapping[str, Any],
    now: datetime,
) -> None:
    """The server took the new password of a login that changed hands, or a
    refusal: whoever is signed in now is ended, also a session begun since the
    press. The moment stays on the wish: `end_reported_late` asks once more."""
    wanted = json.loads(section.wanted or "{}")
    since = wanted.get("changed_hands")
    on = bool(accepts.get("on"))
    if since is None or (on and int(accepts.get("secret_version") or 0) < since):
        return
    before = json.loads(section.applied or "{}")
    _end_running(
        db,
        tenant_id,
        section.access_id,
        accepts["username"],
        "network_control",
        now,
        restore=on
        and not before.get("on", True)
        and before.get("off_as") == message_page.PAGE,
        stays_off=not on,
        handed_over=True,
    )
    del wanted["changed_hands"]
    wanted["changed_taken"] = now.isoformat()
    section.wanted = json.dumps(wanted, sort_keys=True)
    db.flush()


def end_reported_late(db: Session, tenant_id: UUID, now: datetime) -> int:
    """A sign-in from before the server took the new password may be reported
    only afterwards. Once the time for that has passed, the sessions that began
    before the moment are ended, and the mark goes."""
    wait = timedelta(
        minutes=int(_setting(db, tenant_id, settings.FORMER_REPORT_MINUTES))
    )
    asked = 0
    for part in db.scalars(
        select(DeviceSection)
        .where(
            DeviceSection.tenant_id == tenant_id,
            DeviceSection.section == LOGIN,
            DeviceSection.wanted.contains('"changed_taken"'),
        )
        .with_for_update()
    ).all():
        wanted = json.loads(part.wanted)
        taken = datetime.fromisoformat(wanted["changed_taken"])
        if now < taken + wait:
            continue
        _end_running(
            db,
            tenant_id,
            part.access_id,
            str(wanted["username"]),
            "network_control",
            now,
            stays_off=not wanted["on"],
            handed_over=True,
            begun_before=taken,
        )
        del wanted["changed_taken"]
        part.wanted = json.dumps(wanted, sort_keys=True)
        asked += 1
    db.flush()
    return asked


def _running(
    db: Session, tenant_id: UUID, username: str, begun_before: datetime | None = None
) -> list[tuple[str, str]]:
    try:
        entries = active_contributions(RUNNING_SESSIONS)
    except ContributionError:
        return []
    return [
        session
        for entry in entries
        for session in entry.target(  # type: ignore[attr-defined]
            db,
            tenant_id,
            username,
            *(() if begun_before is None else (begun_before,)),
        )
    ]


def _forget_session_ends(db: Session, tenant_id: UUID, access_id: UUID) -> None:
    """It may sign in again: nothing still waits to end its sessions."""
    for part in _sections(db, tenant_id, access_id):
        if not part.section.startswith(_SESSION) or json.loads(part.wanted or "{}").get(
            "handed_over"
        ):
            continue  # the former holder's session ends whatever is set now
        for change in db.scalars(
            select(DeviceChange)
            .where(
                DeviceChange.tenant_id == tenant_id,
                DeviceChange.section_id == part.id,
                DeviceChange.state.in_((ChangeStatus.APPROVAL, ChangeStatus.APPROVED)),
            )
            .with_for_update()
        ):
            move_change(change, ChangeStatus.CANCELLED, reasons.said("wish_changed"))
        part.wanted, part.difference = "", None
    db.flush()


def session_unclosable(db: Session, *, tenant_id: UUID, login_id: UUID) -> bool:
    """The login is wished off and its sessions are to be ended, and nothing
    that sees sessions runs: a person has to end them at the equipment."""
    access = _by_ref(db, tenant_id, f"login:{login_id}")
    if access is None:
        return False
    wanted = next(
        (
            json.loads(part.wanted)
            for part in _sections(db, tenant_id, access.id)
            if part.section == LOGIN and part.wanted
        ),
        None,
    )
    if wanted is None or wanted["on"] or not wanted["end_session"]:
        return False
    try:
        return not active_contributions(RUNNING_SESSIONS)
    except ContributionError:
        return True


def login_waits(db: Session, *, tenant_id: UUID, login_id: UUID) -> str:
    """Why the sign-in server does not hold what is wished, or ""."""
    access = _by_ref(db, tenant_id, f"login:{login_id}")
    if access is None:
        return "nothing is wished for this login"
    if all(
        part.difference == "" or not part.wanted
        for part in _sections(db, tenant_id, access.id)
    ):
        return ""
    login = next(
        (
            json.loads(part.wanted)
            for part in _sections(db, tenant_id, access.id)
            if part.section == LOGIN and part.wanted
        ),
        None,
    )
    if login is not None and login["on"] and speed_of(login) is None:
        return NO_SPEED
    for part in _sections(db, tenant_id, access.id):
        if part.section == LOGIN and part.wanted:
            why = sending.why_not(db, access, part)
            if why:
                return why
    found = sending.policy(db, tenant_id, access.connection)
    if found is not None and found.stopped_at is not None:
        return f"not sent: {found.stopped_why}"
    return "waiting to be sent"


def login_secret(
    db: Session,
    *,
    tenant_id: UUID,
    credential_id: str,
    secret_version: int,
    projection_request_ref: str,
) -> str:
    """The password for a change that is on its way, from the login's owner.
    Refused for anything else: while nothing is sent, nothing is on its way."""
    _, _, login_id = credential_id.partition(":")
    asked = (credential_id, secret_version, projection_request_ref)
    names = ("credential_id", "secret_version", "projection_request_ref")
    waiting = False
    # a login being moved may be written to either server
    for ref in (f"login:{login_id}", f"{_OLD}{login_id}"):
        access = _by_ref(db, tenant_id, ref)
        change = (
            None if access is None else open_change(db, tenant_id, access.id, False)
        )
        if change is not None and change.state is ChangeStatus.WAITING:
            body = json.loads(change.steps)["input"]
            waiting = waiting or tuple(body.get(name) for name in names) == asked
    if not waiting:
        raise DeviceError("no change waits for this password")
    entries = active_contributions(LOGIN_SECRET)
    if not entries:
        raise DeviceError("nobody holds login passwords")
    return str(
        entries[0].target(  # type: ignore[attr-defined]
            db, tenant_id, UUID(login_id), secret_version, projection_request_ref
        )
    )


def ask_look(db: Session, *, tenant_id: UUID, section_id: UUID) -> None:
    _one(db, tenant_id, DeviceSection, section_id).look_asked = True
    db.flush()


def record_seen(
    db: Session,
    *,
    tenant_id: UUID,
    section_id: UUID,
    answer: Mapping[str, Any],
    now: datetime,
) -> list[str]:
    row = _one(db, tenant_id, DeviceSection, section_id)
    part = section_of(row.section)
    wanted, unsent = _effective(row, _secrets(db, tenant_id, row.access_id))
    seen = part.observed(answer, wanted)
    if row.applied:
        seen["applied"] = json.loads(row.applied)
    gone: list[str] = []
    if row.section == "remote_access" and row.wanted == row.shut:
        held = seen.get("parameters", {})
        gone = sorted(p for p in wanted["parameters"] if p not in held)
        # an answer with none of the paths is never "shut"
        if seen.get("stored") is False and 0 < len(gone) < len(wanted["parameters"]):
            seen["missing"] = gone
            wanted = _without_missing(wanted, seen)
        else:
            gone = []
    differ = part.differences(wanted, seen) + [s.path for s in unsent]
    row.seen = json.dumps(seen, sort_keys=True)
    row.seen_at = now
    row.difference = ", ".join(differ)
    row.look_asked = False
    row.look_failed = f"not on the device: {', '.join(gone)}"[:120] if gone else None
    db.flush()
    return differ


def look(
    open_session: OpenSession,
    carrier: Carrier,
    tenant_id: UUID,
    section_id: UUID,
    now: datetime,
) -> bool:
    """Read the device; whether it answered."""
    with open_session() as db:
        row = _one(db, tenant_id, DeviceSection, section_id)
        access = _one(db, tenant_id, DeviceAccess, row.access_id)
        if not row.wanted:
            row.look_asked = False
            return False
        part = section_of(row.section)
        wanted, _ = _effective(row, _secrets(db, tenant_id, access.id))
        asked_of = row.wanted_at
        capability_id, payload = part.read(wanted)
        # only sealed values: nothing to ask the device
        silent = not capability_id or payload.get("paths") == []
        if access.address:
            payload["device_address"] = access.address
        if kinds.of(access.device_type).home:
            payload["device"] = access.remote_ref
        connection = access.connection
    try:
        answer = (
            {}
            if silent
            else carrier.read(
                open_session, tenant_id, connection, capability_id, payload
            )
        )
        with open_session() as db:
            # a wish changed meanwhile is read again
            if _one(db, tenant_id, DeviceSection, section_id).wanted_at != asked_of:
                return False
            record_seen(
                db, tenant_id=tenant_id, section_id=section_id, answer=answer, now=now
            )
        return True
    except (LookupError, SectionError) as exc:
        with open_session() as db:
            row = _one(db, tenant_id, DeviceSection, section_id)
            row.look_asked = False
            row.look_failed = str(exc)[:120] or "no_answer"
        return False


# ── restarts, factory resets and looking now ────────────────────────────────


def ask_restart(
    db: Session,
    *,
    tenant_id: UUID,
    access_id: UUID,
    what: str,
    why: str,
    actor_ref: str,
    now: datetime,
) -> str:
    """Ask a device to restart or be reset; the job carries it out. Returns the
    status it starts in."""
    access = _one(db, tenant_id, DeviceAccess, access_id)
    if access.custody is not Custody.OK:
        raise DeviceError("this device is not in service")
    if not why.strip():
        raise DeviceError("say why")
    open_one = db.scalar(
        select(DeviceRestart.id).where(
            DeviceRestart.tenant_id == tenant_id,
            DeviceRestart.access_id == access_id,
            DeviceRestart.state.in_(("asked", "waiting")),
        )
    )
    if open_one is not None:
        raise DeviceError("a restart of this device is not finished")
    # only a device behind the ACS has a way to be restarted from here
    reaches = kinds.of(access.device_type).home
    row = DeviceRestart(
        tenant_id=tenant_id,
        access_id=access_id,
        what=what,
        why=why.strip()[:240],
        asked_by=actor_ref[:200],
        asked_at=now,
        state="asked" if reaches else "not_sent",
        because=None
        if reaches
        else "planned, not sent: nothing restarts this kind of device yet",
    )
    db.add(row)
    db.flush()
    return row.state


def look_now(db: Session, *, tenant_id: UUID, access_id: UUID) -> None:
    """Read every wished part again at the job's next run."""
    wished = [part for part in _sections(db, tenant_id, access_id) if part.wanted]
    if not wished:
        raise DeviceError("nothing is wished on this device to look at")
    for part in wished:
        part.look_asked = True
    db.flush()


def _ended(row: DeviceRestart, state: str, because: str = "") -> None:
    row.state = state
    row.because = because[:120] or None


def _send_restart(
    open_session: OpenSession, carrier: Carrier, tenant_id: UUID, restart_id: UUID
) -> None:
    with open_session() as db:
        row = _one(db, tenant_id, DeviceRestart, restart_id)
        access = _one(db, tenant_id, DeviceAccess, row.access_id)
        if access.custody is not Custody.OK:
            return _ended(row, "not_sent", "this device is not in service")
        if why := _held_back(db, tenant_id, access.device_ref, "restart"):
            return _ended(row, "not_sent", why)
        connection, remote, what = access.connection, access.remote_ref, row.what
        probe = str(_setting(db, tenant_id, settings.RESET_PROBE)).strip()
    reset = what == "factory_reset"
    try:
        found = carrier.read(
            open_session,
            tenant_id,
            connection,
            "acs.device.find.v1",
            {"device": remote},
        )
        marker = found["devices"][0]["last_bootstrap" if reset else "last_boot"]
    except (LookupError, KeyError, IndexError):
        with open_session() as db:
            _ended(
                _one(db, tenant_id, DeviceRestart, restart_id),
                "not_sent",
                "the device did not answer",
            )
        return None
    with open_session() as db:
        row = _one(db, tenant_id, DeviceRestart, restart_id)
        if row.state != "asked":
            return None
        if reset and not probe:
            return _ended(row, "not_sent", "no reset probe is set")
        step: dict[str, Any] = {"device": remote, "expect_marker": marker}
        if reset:
            step["probe"] = probe
        capability = "acs.device.factory_reset.v1" if reset else "acs.device.change.v1"
        command_id = f"device-restart:{row.id}"
        if why := sending.gate(db, tenant_id, connection, capability, command_id):
            return _ended(row, "not_sent", why)
        try:
            row.operation_ref = carrier.send(
                db,
                tenant_id,
                connection,
                capability,
                "device.factory_reset" if reset else "device.reboot",
                step,
                command_id,
            )
            row.state = "waiting"
        except ValueError as exc:
            _ended(row, "not_sent", str(exc))
    return None


def run_restarts(
    open_session: OpenSession, carrier: Carrier, tenant_id: UUID, now: datetime
) -> int:
    with open_session() as db:
        running = [
            (row.id, row.state)
            for row in db.scalars(
                select(DeviceRestart)
                .where(
                    DeviceRestart.tenant_id == tenant_id,
                    # checks of a device are run by their own module
                    DeviceRestart.what.in_(("reboot", "factory_reset")),
                    DeviceRestart.state.in_(("asked", "waiting")),
                )
                .limit(BATCH)
            )
        ]
    sent = 0
    for restart_id, state in running:
        if state == "asked":
            _send_restart(open_session, carrier, tenant_id, restart_id)
            sent += 1
            continue
        with open_session() as db:
            row = _one(db, tenant_id, DeviceRestart, restart_id)
            ended = carrier.outcome(db, tenant_id, str(row.operation_ref))
            if ended == "waiting":
                continue
            _ended(row, ended)
            if ended == "done":
                # what it holds now may not be what is wished
                for part in _sections(db, tenant_id, row.access_id):
                    if part.wanted:
                        part.look_asked = True
    return sent


# ── changes ─────────────────────────────────────────────────────────────────


def _moved_away_first(
    db: Session, tenant_id: UUID, row: DeviceSection, wanted: Mapping[str, Any]
) -> None:
    """A device moved on an OLT leaves its old place before it takes the new."""
    if wanted.get("absent"):
        return
    for other in db.scalars(
        select(DeviceSection).where(
            DeviceSection.tenant_id == tenant_id,
            DeviceSection.access_id == row.access_id,
            DeviceSection.section.startswith("olt_ont:"),
            DeviceSection.id != row.id,
        )
    ):
        held = _wished(other)
        if (
            held.get("absent")
            and held["serial"] == wanted["serial"]
            and other.difference != ""
        ):
            raise DeviceError("take it off its old place first")


def move_ont(
    db: Session,
    *,
    tenant_id: UUID,
    access_id: UUID,
    old: str,
    new: str,
    wanted: Mapping[str, Any],
    actor_ref: str,
    now: datetime,
) -> UUID:
    """Another place on the same OLT: absent at ``old``, then present at
    ``new`` (each ``port:number``)."""
    for name, wish in (
        (old, {"serial": wanted["serial"], "absent": True}),
        (new, wanted),
    ):
        made = set_wanted(
            db,
            tenant_id=tenant_id,
            access_id=access_id,
            section=f"olt_ont:{name}",
            wanted=wish,
            writer="network_control",
            actor_ref=actor_ref,
            now=now,
        )
    return made


def open_change(
    db: Session, tenant_id: UUID, access_id: UUID, closes: bool | None = None
) -> DeviceChange | None:
    """The unfinished change of a device: the ordinary one, the closing one, or
    with ``closes`` None either of them."""
    found = select(DeviceChange).where(
        DeviceChange.tenant_id == tenant_id,
        DeviceChange.access_id == access_id,
        DeviceChange.state.in_(OPEN_STATES),
    )
    if closes is not None:
        found = found.where(DeviceChange.closes.is_(closes))
    return db.scalars(found.limit(1)).first()


def _on_its_way(db: Session, tenant_id: UUID, access_id: UUID) -> bool:
    """Whether a change was handed over and has not ended: all a closing waits
    for."""
    return (
        db.scalar(
            select(DeviceChange.id)
            .where(
                DeviceChange.tenant_id == tenant_id,
                DeviceChange.access_id == access_id,
                DeviceChange.state == ChangeStatus.WAITING,
            )
            .limit(1)
        )
        is not None
    )


def _outdated(part: DeviceSection, steps: Mapping[str, Any]) -> bool:
    """Whether what this change would set is no longer what is wished."""
    wished = _wished(part).get("parameters", {}) if part.wanted else {}
    # what a change sets is a mapping of path to value and type
    return any(
        wished.get(path) != spec for path, spec in steps["input"].get("set", {}).items()
    )


def look_minutes(db: Session, tenant_id: UUID) -> int:
    """How long a look at a device counts."""
    return int(_setting(db, tenant_id, settings.LOOK_MINUTES))


def plan_change(
    db: Session,
    *,
    tenant_id: UUID,
    section_id: UUID,
    requested_by: str,
    now: datetime,
    change_id: UUID | None = None,
    rollout_id: UUID | None = None,
    position: int = 0,
    taking_off: bool = False,
    after: UUID | None = None,
) -> UUID:
    """``taking_off``: the row is removed although it is wished, as the first
    half of a pair. ``after``: the second half, planned from the same look and
    sent once that change is done, when the row will be gone."""
    row = _one(db, tenant_id, DeviceSection, section_id)
    access = _one(db, tenant_id, DeviceAccess, row.access_id)
    valid = timedelta(minutes=int(_setting(db, tenant_id, settings.LOOK_MINUTES)))
    if row.seen is None or row.seen_at is None or now - _aware(row.seen_at) > valid:
        raise DeviceError("look at the device first")
    closes = row.section == "remote_access" and _takes_away(row)
    if after is None and open_change(db, tenant_id, access.id, closes) is not None:
        raise DeviceError("this device has a change that is not finished")
    if _closed_to(access, row.section) or not row.wanted:
        raise DeviceError("this device is being cleared")
    part, seen = section_of(row.section), json.loads(row.seen)
    secrets = _secrets(db, tenant_id, access.id)
    wanted, unsent = _effective(row, secrets)
    wanted = _without_missing(wanted, seen)
    before = row.seen
    if taking_off:
        wanted, unsent = {"absent": True}, []
    elif after is not None:
        seen, before = {"absent": True}, json.dumps({"absent": True})
    differ = part.differences(wanted, seen)
    if not differ and not unsent:
        raise DeviceError("the device is as it should be")
    if row.section.startswith("olt_ont:") and "serial" in wanted:
        _moved_away_first(db, tenant_id, row, wanted)
    steps = part.steps(wanted, seen)
    body = dict(steps[0].input)
    routed = row.section.startswith("router_row:")
    # a router writes a row whole: each of its sealed values goes every time
    given = unsent
    if routed:
        given = _row_secrets(row.section, secrets) if "values" in body else []
    marks = {s.path: mark_of(s) for s in given}
    refs = {f"value{n}": s.path for n, s in enumerate(given)}
    if given and routed:
        for name, path in refs.items():
            body["values"][path.rpartition(":")[2]] = {"secret_ref": name}
    elif given:
        body["set_by_ref"] = [
            {"path": path, "secret_ref": name, "type": "xsd:string"}
            for name, path in refs.items()
        ]
        if not body.get("set"):
            body.pop("set", None)
    change_id = change_id or uuid4()
    harm = ""
    if kinds.of(access.device_type).sign_in:
        applied = json.loads(row.applied) if row.applied else None
        harm = sending.harm_of(row.section.partition(":")[0], wanted, applied)
        if isinstance(part, LoginSwitch):
            # asked once by each change that waits, and by no other
            body["projection_request_ref"] += f"#{change_id}"
    if access.address:
        body["device_address"] = access.address
    if kinds.of(access.device_type).home:
        body["device"] = access.remote_ref
    # access from outside was approved when it was given, and ending it waits
    # for nobody
    # nor does a customer's own change of their own values
    theirs = not differ and all(s.customer_mark == mark_of(s) for s in unsent)
    # a login follows the service's own decision; it is not approved twice
    waits = (
        row.section not in ("remote_access", LOGIN)
        and not row.section.startswith(_SESSION)
        and not theirs
        and bool(_setting(db, tenant_id, settings.NEEDS_APPROVAL))
    )
    title = f"{access.device_ref} {row.section}"
    if taking_off:
        title += " (1 of 2: taken off; the line is down until 2 of 2)"
    elif after is not None:
        title += " (2 of 2: put back)"
    change = DeviceChange(
        id=change_id,
        after_change_id=after,
        harm=harm,
        closes=closes,
        tenant_id=tenant_id,
        access_id=access.id,
        section_id=row.id,
        title=title[:200],
        state=ChangeStatus.APPROVAL if waits else ChangeStatus.APPROVED,
        steps=json.dumps(
            {
                "capability_id": steps[0].capability_id,
                "operation": steps[0].operation,
                "input": body,
                "marks": marks,
                "refs": refs,
                "accepts": (
                    {name: wanted.get(name) for name in part.ACCEPTED}
                    if isinstance(part, LoginSwitch | SessionEnd)
                    else {name: body[name] for name in OLT_WISH if name in body}
                ),
            },
            sort_keys=True,
        ),
        before_at=row.seen_at,
        requested_by=requested_by,
        rollout_id=rollout_id,
        position=position,
    )
    put_secret(change, "before_secret_sealed", before)
    db.add(change)
    db.flush()
    return change.id


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def before_of(change: DeviceChange) -> dict[str, Any]:
    """What the device held before this change."""
    held = open_secret_of(change, "before_secret_sealed")
    return json.loads(held) if held else {}


def start_rollout(
    db: Session,
    *,
    tenant_id: UUID,
    name: str,
    section: str,
    requested_by: str,
    now: datetime,
    rollout_id: UUID | None = None,
) -> UUID:
    """Every device whose ``section`` differs from what it should be, the first
    one alone. All or none are planned."""
    section_ids = db.scalars(
        select(DeviceSection.id)
        .where(
            DeviceSection.tenant_id == tenant_id,
            DeviceSection.section == section,
            DeviceSection.difference != "",
        )
        .order_by(DeviceSection.id)
    ).all()
    if not section_ids:
        raise DeviceError("no device differs in that part")
    rollout = DeviceRollout(
        id=rollout_id or uuid4(),
        tenant_id=tenant_id,
        name=name.strip(),
        section=section,
        state=RolloutStatus.RUNNING,
        created_by=requested_by,
    )
    db.add(rollout)
    db.flush()
    for position, section_id in enumerate(section_ids):
        plan_change(
            db,
            tenant_id=tenant_id,
            section_id=section_id,
            requested_by=requested_by,
            now=now,
            rollout_id=rollout.id,
            position=position,
        )
    return rollout.id


def stop_rollout(db: Session, *, tenant_id: UUID, rollout_id: UUID, why: str) -> None:
    """Nothing more of the group is sent; what was not sent is cancelled."""
    # here, not at the top: the manifest imports this module
    from dotmac_network_control.manifest import module

    rollout: DeviceRollout = _one(db, tenant_id, DeviceRollout, rollout_id)
    with acting(db, module, DeviceRollout, "stopped_by_system", cause=_cause()):
        rollout.state = RolloutStatus.STOPPED
        rollout.stopped_because = why[:120]
    for change in db.scalars(
        select(DeviceChange)
        .where(
            DeviceChange.tenant_id == tenant_id,
            DeviceChange.rollout_id == rollout_id,
            DeviceChange.state.in_((ChangeStatus.APPROVAL, ChangeStatus.APPROVED)),
        )
        .with_for_update()
    ):
        move_change(change, ChangeStatus.CANCELLED, reasons.said("group_stopped"))
    db.flush()


def _turn(db: Session, tenant_id: UUID, change: DeviceChange) -> bool:
    """Whether a group change may be sent now."""
    if change.rollout_id is None:
        return True
    rollout = _one(db, tenant_id, DeviceRollout, change.rollout_id)
    if rollout.state is not RolloutStatus.RUNNING:
        return False
    if change.position == 0:
        return True
    states = db.execute(
        select(DeviceChange.position, DeviceChange.state).where(
            DeviceChange.tenant_id == tenant_id,
            DeviceChange.rollout_id == rollout.id,
        )
    ).all()
    if dict((p, s) for p, s in states)[0] is not ChangeStatus.DONE:
        return False
    out = sum(1 for _, state in states if state is ChangeStatus.WAITING)
    return out < int(_setting(db, tenant_id, settings.ROLLOUT_BATCH))


def _held_back(db: Session, tenant_id: UUID, device_ref: str, section: str) -> str:
    """Why another module holds this back, or "". A check that can't answer
    holds it back. Access from outside is not asked: ending waits for nobody."""
    if section == "remote_access":
        return ""
    try:
        for check in active_contributions(MAY_SEND):
            with db.begin_nested():
                why = check.ask(  # type: ignore[attr-defined]
                    db, tenant_id=tenant_id, device_ref=device_ref, section=section
                )
            if why:
                return str(why)
    except Exception:
        return "whether this may be sent could not be checked"
    return ""


_ENDED_BADLY: Final = (
    ChangeStatus.REFUSED,
    ChangeStatus.NOT_SENT,
    ChangeStatus.CANCELLED,
)


def _drop_half(db: Session, change: DeviceChange) -> None:
    move_change(change, ChangeStatus.CANCELLED, reasons.said("with_its_pair"))
    db.flush()


def _pair_holds(db: Session, tenant_id: UUID, change: DeviceChange) -> bool:
    """Whether this half of a pair may not be sent now; a half whose other half
    will never be carried out is cancelled here."""
    if change.after_change_id is not None:
        first = _one(db, tenant_id, DeviceChange, change.after_change_id)
        if first.state is ChangeStatus.DONE:
            return False
        if first.state in _ENDED_BADLY:
            _drop_half(db, change)
        return True
    second = db.scalars(
        select(DeviceChange)
        .where(
            DeviceChange.tenant_id == tenant_id,
            DeviceChange.after_change_id == change.id,
        )
        .limit(1)
    ).first()
    if second is None:
        return False
    if second.state in _ENDED_BADLY:
        _drop_half(db, change)
        return True
    # not taken off before putting it back may be sent too
    return second.state is ChangeStatus.APPROVAL


def end_broken_pairs(db: Session, tenant_id: UUID) -> None:
    """A pair goes together: what waits for a half that failed, was refused or
    was cancelled is cancelled too."""
    for second in db.scalars(
        select(DeviceChange).where(
            DeviceChange.tenant_id == tenant_id,
            DeviceChange.after_change_id.is_not(None),
        )
    ).all():
        first = _one(db, tenant_id, DeviceChange, second.after_change_id)
        if second.state in (ChangeStatus.APPROVAL, ChangeStatus.APPROVED):
            if first.state in _ENDED_BADLY:
                _drop_half(db, second)
        elif second.state in _ENDED_BADLY and first.state in (
            ChangeStatus.APPROVAL,
            ChangeStatus.APPROVED,
        ):
            _drop_half(db, first)


def _peer_waiting() -> Any:
    """Sections of peers that are taken off and put back: planned by their own
    job only, so that nothing writes over the old row."""
    return (
        select(WireguardPeer.id)
        .where(
            WireguardPeer.tenant_id == DeviceSection.tenant_id,
            WireguardPeer.access_id == DeviceSection.access_id,
            DeviceSection.section
            == literal("router_row:wireguard_peer:") + WireguardPeer.name,
            WireguardPeer.state.in_(("rekey", "back")),
        )
        .exists()
    )


def _now_off(db: Session, tenant_id: UUID, section: DeviceSection) -> None:
    """A row taken off and wished back is off the router from here."""
    name = section.section.removeprefix("router_row:wireguard_peer:")
    if name == section.section:
        return
    peer = db.scalar(
        select(WireguardPeer).where(
            WireguardPeer.tenant_id == tenant_id,
            WireguardPeer.access_id == section.access_id,
            WireguardPeer.name == name,
            WireguardPeer.state == "rekey",
        )
    )
    if peer is not None:
        peer.state = "back"


def send(
    db: Session,
    carrier: Carrier,
    *,
    tenant_id: UUID,
    change_id: UUID,
) -> bool:
    """Hand one approved change over, once: the claim and the queued operation
    are saved together or not at all."""
    change = _one(db, tenant_id, DeviceChange, change_id)
    if change.state is not ChangeStatus.APPROVED or not _turn(db, tenant_id, change):
        return False
    access = _one(db, tenant_id, DeviceAccess, change.access_id)
    part = _one(db, tenant_id, DeviceSection, change.section_id)
    if _closed_to(access, part.section) or not part.wanted:
        return False
    if _another_holder(db, access, change):
        move_change(change, ChangeStatus.CANCELLED, reasons.said("device_released"))
        return False
    if _pair_holds(db, tenant_id, change):
        return False
    if part.section.startswith("preset:") and not _setting(
        db, tenant_id, settings.DEVICE_PRESETS
    ):
        return False
    said = json.loads(change.steps)
    if change.closes:
        if _on_its_way(db, tenant_id, access.id):
            return False
    elif open_change(db, tenant_id, access.id, True) is not None:
        return False  # access is being shut: this goes afterwards
    elif part.section == "remote_access" and _outdated(part, said):
        # an opening planned before access ended is never sent after it
        move_change(change, ChangeStatus.CANCELLED, reasons.said("wish_changed"))
        db.flush()
        return False
    held = {s.path: s for s in _secrets(db, tenant_id, access.id)}
    opened: dict[str, str] = {}
    for name, path in said["refs"].items():
        row = held.get(path)
        if row is None or mark_of(row) != said["marks"][path]:
            move_change(change, ChangeStatus.CANCELLED, reasons.said("wish_changed"))
            db.flush()
            return False
        opened[name] = str(open_secret_of(row, "value_secret_sealed"))
    why = _held_back(db, tenant_id, access.device_ref, part.section)
    if (
        said["capability_id"] in RADIUS_CHANGES
        and not why
        and said["operation"] != sending.GIVE_BACK
    ):
        take_over = said["operation"] == TAKE_OVER
        why = sending.why_not(db, access, part, take_over=take_over)
        if not why and take_over:
            why = sending.CLOCK if sending.clock_off(db, tenant_id) else ""
        elif not why:
            why = sending.may_go(db, access, change.harm)
        if why == sending.HELD:
            # never sent later without being decided again
            part.held_at = sending.database_now(db)
    # the same gate the integrator asks, asked here to say why
    why = why or sending.gate(
        db,
        tenant_id,
        access.connection,
        said["capability_id"],
        f"device-change:{change.id}",
    )
    limited = said["capability_id"] in kinds.written("hourly_limit")
    keeps = said["capability_id"] in kinds.written("config_first")
    if not why and limited:
        now = sending.database_now(db)
        lately = db.scalar(
            select(func.count())
            .select_from(DeviceChange)
            .where(
                DeviceChange.tenant_id == tenant_id,
                DeviceChange.access_id == access.id,
                DeviceChange.sent_at > now - timedelta(hours=1),
            )
        )
        limit = int(_setting(db, tenant_id, settings.OLT_ADDITIONS_PER_HOUR))
        if int(lately or 0) >= limit:
            return False  # waits for the next hour
    if not why and keeps:
        now = sending.database_now(db)
        if not olt_writes.kept_today(access, now):
            if olt_writes.keeping_failed(access, now):
                why = "not sent: its configuration could not be kept first"
            else:
                access.config_asked = True  # waits for the configurations job
                db.flush()
                return False
    if why:
        move_change(change, ChangeStatus.NOT_SENT, reasons.said(why[:120]))
        _failed(db, tenant_id, change)
        db.flush()
        return False
    try:
        change.operation_ref = carrier.send(
            db,
            tenant_id,
            access.connection,
            said["capability_id"],
            said["operation"],
            said["input"],
            f"device-change:{change.id}",
            opened or None,
        )
        move_change(change, ChangeStatus.WAITING)
        change.sent_at = sending.database_now(db)
    except ValueError as exc:
        move_change(change, ChangeStatus.NOT_SENT, reasons.said(str(exc)[:120]))
        _failed(db, tenant_id, change)
    db.flush()
    return True


def _failed(db: Session, tenant_id: UUID, change: DeviceChange) -> None:
    if change.rollout_id is not None:
        stop_rollout(
            db, tenant_id=tenant_id, rollout_id=change.rollout_id, why="failed"
        )


def _unsure(db: Session, tenant_id: UUID, change: DeviceChange, now: datetime) -> bool:
    """A login's change whose answer was lost, as something that can be sent
    again. The server changes its rows and our mark in one step, so sending the
    wish once more is safe. What it may hold is taken as the worse of the two:
    off if either was, the old name still to be removed, attributes unknown."""
    section = _one(db, tenant_id, DeviceSection, change.section_id)
    if section.section != LOGIN:
        return False
    said = json.loads(change.steps)
    accepts = said.get("accepts")
    switched = said.get("operation") not in (TAKE_OVER, sending.GIVE_BACK)
    if switched and accepts and section.applied:
        before = json.loads(section.applied)
        same = before.get("secret_version") == accepts.get("secret_version")
        section.applied = json.dumps(
            {
                **accepts,
                "username": before.get("username", accepts.get("username")),
                "secret_version": accepts.get("secret_version") if same else None,
                # what it had, and a mark that makes it differ
                "attributes": {**(before.get("attributes") or {}), "unsure": "1"},
                "on": bool(before.get("on") and accepts.get("on")),
            }
        )
        record_seen(db, tenant_id=tenant_id, section_id=section.id, answer={}, now=now)
    change.reason = reasons.said("answer_lost")
    return True


def _lost_try(db: Session, tenant_id: UUID, section_id: UUID) -> dict[str, Any] | None:
    """What the newest try with a lost answer said, since the login was last
    given back."""
    for reason, steps in db.execute(
        select(DeviceChange.reason, DeviceChange.steps)
        .where(
            DeviceChange.tenant_id == tenant_id,
            DeviceChange.section_id == section_id,
            DeviceChange.sent_at.is_not(None),
        )
        .order_by(DeviceChange.sent_at.desc())
    ):
        said = json.loads(steps)
        if said.get("operation") == sending.GIVE_BACK:
            return None
        if reason in reasons.LOST:
            return said.get("accepts")
    return None


def follow(
    open_session: OpenSession,
    carrier: Carrier,
    tenant_id: UUID,
    change_id: UUID,
    now: datetime,
) -> ChangeStatus:
    """Ask how a handed-over change ended. Done only once the device, read
    again, is as wished. Never sends."""
    with open_session() as db:
        change = _one(db, tenant_id, DeviceChange, change_id)
        if change.state not in (ChangeStatus.WAITING, ChangeStatus.UNKNOWN):
            return change.state
        section_id = change.section_id
        ended = carrier.outcome(db, tenant_id, str(change.operation_ref))
        if ended == "waiting":
            return ChangeStatus.WAITING
        section = _one(db, tenant_id, DeviceSection, section_id)
        if not section.wanted:
            # taken back meanwhile: how it ended is all there is to know
            move_change(change, ChangeStatus(ended))
            return change.state
        operation = json.loads(change.steps).get("operation")
        removal = operation == "row.remove"
        if ended == "done" and operation == sending.GIVE_BACK:
            # nothing to read back: the server holds it as it did
            access = _one(db, tenant_id, DeviceAccess, change.access_id)
            access.adopted_at = None
            section.applied = section.difference = None
            move_change(change, ChangeStatus.DONE)
            return change.state
        if ended == "done":
            accepts = json.loads(change.steps).get("accepts")
            access = _one(db, tenant_id, DeviceAccess, change.access_id)
            if section.section == LOGIN and access.adopted_at is None:
                if operation == TAKE_OVER:
                    # an earlier try whose answer was lost: the server holds
                    # what that one said, not what is wished since
                    accepts = _lost_try(db, tenant_id, section.id) or accepts
                access.adopted_at = now
            if section.section == LOGIN and accepts and accepts.get("on"):
                _restart_running(db, tenant_id, section, accepts, now)
            elif section.section == LOGIN and accepts:
                _end_refused_sessions(db, tenant_id, section, accepts, now)
            if section.section == LOGIN and accepts:
                _end_former(db, tenant_id, section, accepts, now)
            if accepts is not None and (
                section.section.startswith(("olt_ont:", LOGIN))
            ):
                section.applied = json.dumps(accepts) if accepts else None
            marks = json.loads(change.steps).get("marks", {})
            for row in _secrets(db, tenant_id, change.access_id):
                if row.path in marks:
                    row.sent = marks[row.path]
                    row.taken_at = now
    matches = False
    if ended in ("done", "unknown"):
        if look(open_session, carrier, tenant_id, section_id, now):
            with open_session() as db:
                read = _one(db, tenant_id, DeviceSection, section_id)
                matches = not read.difference
                if removal:
                    # gone, whatever is wished since
                    matches = "absent" in json.loads(read.seen or "{}")
    with open_session() as db:
        change = _one(db, tenant_id, DeviceChange, change_id)
        if change.state not in (ChangeStatus.WAITING, ChangeStatus.UNKNOWN):
            return change.state
        first = change.state is ChangeStatus.WAITING
        if ended == "unknown" and _unsure(db, tenant_id, change, now):
            move_change(change, ChangeStatus.REFUSED)
        elif ended in ("refused", "not_sent"):
            move_change(change, ChangeStatus(ended))
            why = carrier.why(db, tenant_id, str(change.operation_ref))
            said = REFUSALS.get(why) or olt_writes.refusal(why)
            change.reason = change.reason or reasons.said(said[:120]) or None
        else:
            move_change(change, ChangeStatus.DONE if matches else ChangeStatus.UNKNOWN)
            # the answer was lost and the look found it taken
            section = _one(db, tenant_id, DeviceSection, section_id)
            accepts = json.loads(change.steps).get("accepts")
            if matches and section.section == LOGIN and accepts:
                _end_former(db, tenant_id, section, accepts, now)
        if change.state is not ChangeStatus.DONE:
            _failed(db, tenant_id, change)
        elif removal:
            _now_off(db, tenant_id, _one(db, tenant_id, DeviceSection, section_id))
        access = _one(db, tenant_id, DeviceAccess, change.access_id)
        if change.state is ChangeStatus.DONE and kinds.of(access.device_type).sign_in:
            # the change followed is over now: a move may go on
            db.flush()
            _moved_on(db, access, now)
        if first and kinds.of(access.device_type).olt:
            why = carrier.why(db, tenant_id, str(change.operation_ref))
            section = _one(db, tenant_id, DeviceSection, section_id)
            olt_writes.written(db, access, section, change, ended, why, now)
        # a taking over that found other rows is no fault of the server, and a
        # change never sent says nothing of it either way
        if (
            first
            and change.state is not ChangeStatus.NOT_SENT
            and kinds.of(access.device_type).sign_in
            and json.loads(change.steps)["operation"] != TAKE_OVER
        ):
            good = change.state is ChangeStatus.DONE
            sending.ended(db, tenant_id, access.connection, good=good)
        return change.state


# ── access from outside (remote-access intents) ─────────────────────────────


def carry_remote_access(
    db: Session,
    *,
    tenant_id: UUID,
    device_ref: str,
    opened: bool,
    actor_ref: str,
    now: datetime,
    until: datetime | None = None,
) -> UUID:
    """A grant given or ended: wish it on the device. The change follows the
    same look, approval and carry-out as any other."""
    access = access_of(db, tenant_id, device_ref)
    if access is None:
        raise DeviceError("that device is not reached by any connection")
    said = str(_setting(db, tenant_id, settings.REMOTE_ACCESS_PARAMETERS))
    part = db.scalar(_remote_part(tenant_id, access.id))
    if opened:
        wanted = remote_access_values(said, opened=True, until=until)
        shut = remote_access_values(said, opened=False)
        if part is not None and part.shut:
            # a path opened under an earlier setting is still shut with the rest,
            # until the device itself shows there is nothing to shut
            before = json.loads(part.shut).get("parameters", {})
            left = {
                path: spec
                for path, spec in before.items()
                if not _nothing_to_shut(part, path, spec)
            }
            shut = {"parameters": {**left, **shut["parameters"]}}
    else:
        # what was kept at the opening; the setting only where nothing was
        wanted = (
            json.loads(part.shut)
            if part is not None and part.shut
            else remote_access_values(said, opened=False)
        )
        shut = wanted
    section_id = set_wanted(
        db,
        tenant_id=tenant_id,
        access_id=access.id,
        section="remote_access",
        wanted=wanted,
        writer="remote_access",
        actor_ref=actor_ref,
        now=now,
        closing=not opened,
    )
    _one(db, tenant_id, DeviceSection, section_id).shut = json.dumps(
        shut, sort_keys=True
    )
    db.flush()
    return section_id


def _nothing_to_shut(part: DeviceSection, path: str, spec: Any) -> bool:
    """A fresh answer to a wish that held the path shows it absent or shut."""
    if not part.seen or path not in _wished(part).get("parameters", {}):
        return False
    seen = json.loads(part.seen)
    held = seen.get("parameters", {})
    if seen.get("stored") is not False or not held:
        return False
    one = {"parameters": {path: spec}}
    return path not in held or not Parameters("remote_access").differences(one, seen)


def _without_missing(wanted: dict[str, Any], seen: Mapping[str, Any]) -> dict[str, Any]:
    """While shutting, what the device no longer has is not sent: one missing
    path never stops the others being shut."""
    gone = set(seen.get("missing", ()))
    if not gone:
        return wanted
    held = wanted["parameters"]
    return {"parameters": {k: v for k, v in held.items() if k not in gone}}


def _takes_away(row: DeviceSection) -> bool:
    """Whether sending this wish only takes access away: every value it would
    set is the shut one, or ends the device's own open time earlier."""
    if row.wanted == row.shut:
        return True
    if not row.seen or not row.shut or not row.wanted:
        return False
    wanted, seen = _wished(row), json.loads(row.seen)
    shut = json.loads(row.shut).get("parameters", {})
    held = seen.get("parameters", {})
    for path in Parameters("remote_access").differences(wanted, seen):
        said = wanted["parameters"][path]
        if said == shut.get(path):
            continue
        if path in shut:
            return False
        before, after = _moment(held.get(path)), _moment(said["value"])
        if before is None or after is None or after >= before:
            return False
    return True


def _moment(said: object) -> datetime | None:
    try:
        return _aware(datetime.fromisoformat(str(said)))
    except ValueError:
        return None


def _taking_away(db: Session, tenant_id: UUID) -> list[UUID]:
    rows = db.scalars(
        select(DeviceSection).where(
            DeviceSection.tenant_id == tenant_id,
            DeviceSection.section == "remote_access",
        )
    )
    return [row.id for row in rows if _takes_away(row)]


def _remote_part(tenant_id: UUID, access_id: UUID) -> Any:
    return (
        select(DeviceSection)
        .where(
            DeviceSection.tenant_id == tenant_id,
            DeviceSection.access_id == access_id,
            DeviceSection.section == "remote_access",
        )
        .with_for_update()
    )


def remote_access_confirmed(
    db: Session,
    *,
    tenant_id: UUID,
    device_ref: str,
    opened: bool,
    until: datetime,
) -> bool:
    """Only the device's own answer, read after the wish and matching it, counts.
    What the ACS only stores does not. Where it is not so yet, the device is
    read again at the next run."""
    access = _by_ref(db, tenant_id, device_ref)
    if access is None:
        return False
    part = db.scalar(_remote_part(tenant_id, access.id))
    if part is None:
        return False
    if opened:
        try:
            wished = remote_access_values(
                str(_setting(db, tenant_id, settings.REMOTE_ACCESS_PARAMETERS)),
                opened=True,
                until=until,
            )
        except SectionError:
            return False
        expected = json.dumps(wished, sort_keys=True)
    else:
        expected = part.shut
    # a change still on its way could land after what was last read
    on_the_way = db.scalar(
        select(DeviceChange.id)
        .where(
            DeviceChange.tenant_id == tenant_id,
            DeviceChange.section_id == part.id,
            DeviceChange.state == ChangeStatus.WAITING,
        )
        .limit(1)
    )
    if (
        on_the_way is None
        and part.wanted == expected
        and part.seen is not None
        and part.seen_at is not None
        and _aware(part.seen_at) >= _aware(part.wanted_at)
        and part.difference == ""
        and json.loads(part.seen).get("stored") is False
    ):
        return True
    part.look_asked = True
    db.flush()
    return False


# ── sealed values and a customer's own Wi-Fi ────────────────────────────────


def add_secret(
    db: Session,
    *,
    tenant_id: UUID,
    access_id: UUID,
    path: str,
    secret_id: UUID | None = None,
) -> UUID:
    """A place for a value that is never shown; the value itself is set on the
    record's hidden field."""
    access = _one(db, tenant_id, DeviceAccess, access_id)
    if access.custody is not Custody.OK:
        raise DeviceError("this device is being cleared")
    if kinds.of(access.device_type).router:
        row_field(path.strip())
    elif not kinds.of(access.device_type).sealed_values:
        raise DeviceError("sealed values are sent to a router or through the ACS")
    if not path.strip():
        raise DeviceError("name the device value")
    row = DeviceSecret(
        id=secret_id or uuid4(),
        tenant_id=tenant_id,
        access_id=access_id,
        path=path.strip(),
    )
    db.add(row)
    db.flush()
    return row.id


def _paths(db: Session, tenant_id: UUID, spec: Any) -> list[str]:
    said = str(_setting(db, tenant_id, spec))
    return [path.strip() for path in said.split(",") if path.strip()]


def _wifi_name(value: str) -> str:
    if len(value.encode()) > 32:
        raise DeviceError("a Wi-Fi name is at most 32 characters")
    return value


def _wifi_key(value: str) -> str:
    if not 8 <= len(value) <= 63 or not value.isascii() or not value.isprintable():
        raise DeviceError("a Wi-Fi key is 8 to 63 plain characters")
    return value


def checked_value(field: str, value: str) -> str:
    """The value as it would be held, or refused in words that don't repeat it."""
    if field == "wifi_name":
        return _wifi_name(value)
    if field == "wifi_key":
        return _wifi_key(value)
    return CUSTOMER_LAN[field.removeprefix("lan_")][1](value)


def paths_of(db: Session, tenant_id: UUID, spec: Any) -> list[str]:
    return _paths(db, tenant_id, spec)


def secrets_of(db: Session, tenant_id: UUID, access_id: UUID) -> list[DeviceSecret]:
    return _secrets(db, tenant_id, access_id)


def setting(db: Session, tenant_id: UUID, spec: Any) -> Any:
    return _setting(db, tenant_id, spec)


def locked_access(db: Session, tenant_id: UUID, access_id: UUID) -> DeviceAccess:
    return _one(db, tenant_id, DeviceAccess, access_id)


def opened(row: DeviceSecret) -> str | None:
    """A value the customer may be shown again (a name, an address)."""
    return open_secret_of(row, "value_secret_sealed")


def customer_wifi(
    db: Session,
    *,
    tenant_id: UUID,
    access_id: UUID,
    name: str | None,
    key: str | None,
    now: datetime,
    own: bool = True,
) -> None:
    """A change of Wi-Fi name and key. Whoever calls this has already made sure
    the device is the customer's. ``own``: the customer's own; a colleague's is
    not marked as theirs, and waits for approval like any change (D-1431)."""
    wanted = []
    if name:
        wanted.append((settings.WIFI_NAME_PARAMETERS, _wifi_name(name)))
    if key:
        wanted.append((settings.WIFI_KEY_PARAMETERS, _wifi_key(key)))
    if not wanted:
        raise DeviceError("say what to change")
    _customer_values(db, tenant_id, access_id, wanted, now, "changing Wi-Fi", own)


def _customer_values(
    db: Session,
    tenant_id: UUID,
    access_id: UUID,
    wanted: list[tuple[Any, str]],
    now: datetime,
    what: str,
    own: bool = True,
) -> None:
    _one(db, tenant_id, DeviceAccess, access_id)
    for spec, value in wanted:
        paths = _paths(db, tenant_id, spec)
        if not paths:
            raise DeviceError(f"{what} here is not set up")
        held = {s.path: s for s in _secrets(db, tenant_id, access_id)}
        for path in paths:
            row = held.get(path)
            if row is None:
                made = add_secret(
                    db, tenant_id=tenant_id, access_id=access_id, path=path
                )
                row = _one(db, tenant_id, DeviceSecret, made)
            elif _one(db, tenant_id, DeviceAccess, access_id).custody is not Custody.OK:
                raise DeviceError("this device is being cleared")
            put_secret(row, "value_secret_sealed", value)
            row.changed_at = now
            row.customer_mark = mark_of(row) if own else None
            row.held_why = row.given_account = None
    db.flush()


#: The only ranges a home network is given from, named: what else Python calls
#: private (documentation, testing and reserved ranges) reaches nobody at home.
_HOME_RANGES: Final = tuple(
    ipaddress.IPv4Network(block)
    for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def _at_home(address: ipaddress.IPv4Address) -> bool:
    return any(address in block for block in _HOME_RANGES)


def _lan_address(value: str) -> str:
    try:
        address = ipaddress.IPv4Address(value.strip())
    except ValueError:
        raise DeviceError("an address is written like 192.168.1.1") from None
    if not _at_home(address):
        raise DeviceError(
            "a home network uses addresses in 10.0.0.0/8, 172.16.0.0/12 "
            "or 192.168.0.0/16"
        )
    return str(address)


def _lan_mask(value: str) -> str:
    try:
        network = ipaddress.IPv4Network(f"0.0.0.0/{value.strip()}")
    except ValueError:
        raise DeviceError("a mask is written like 255.255.255.0") from None
    if not 8 <= network.prefixlen <= 30:
        raise DeviceError("a home network mask is /8 to /30")
    return str(network.netmask)


def _name_servers(value: str) -> str:
    said = [part.strip() for part in value.split(",") if part.strip()]
    if not 1 <= len(said) <= 3:
        raise DeviceError("name one to three servers")
    try:
        return ",".join(str(ipaddress.IPv4Address(part)) for part in said)
    except ValueError:
        raise DeviceError("a name server is an address") from None


#: A customer's own home network, beside their Wi-Fi: what, where it goes and
#: how it is checked. One value at a time: the first and last address given out
#: are checked against what is already held; the address and mask are not, or a
#: home could never move to another block.
CUSTOMER_LAN: Final = {
    "address": (settings.LAN_ADDRESS_PARAMETERS, _lan_address),
    "mask": (settings.LAN_MASK_PARAMETERS, _lan_mask),
    "pool_start": (settings.LAN_POOL_START_PARAMETERS, _lan_address),
    "pool_end": (settings.LAN_POOL_END_PARAMETERS, _lan_address),
    "dns": (settings.LAN_DNS_PARAMETERS, _name_servers),
}


def _inside_home(
    db: Session, tenant_id: UUID, access_id: UUID, what: str, value: str
) -> None:
    """A first or last address given out lies inside the home's own block,
    is not the home's own address, and the two are in order."""
    held = {s.path: s for s in _secrets(db, tenant_id, access_id)}

    def of(name: str) -> str | None:
        for path in _paths(db, tenant_id, CUSTOMER_LAN[name][0]):
            if path in held and held[path].value_secret_sealed is not None:
                return open_secret_of(held[path], "value_secret_sealed")
        return None

    address, mask = of("address"), of("mask")
    if address is None or mask is None:
        return
    block = ipaddress.IPv4Network(f"{address}/{mask}", strict=False)
    given = ipaddress.IPv4Address(value)
    if (
        given not in block
        or given in (block.network_address, block.broadcast_address)
        or value == address
    ):
        raise DeviceError("name an address inside the home network")
    other = of("pool_end" if what == "pool_start" else "pool_start")
    if other is None or ipaddress.IPv4Address(other) not in block:
        return
    first, last = (value, other) if what == "pool_start" else (other, value)
    if ipaddress.IPv4Address(first) > ipaddress.IPv4Address(last):
        raise DeviceError("the first address comes before the last")


def customer_lan(
    db: Session,
    *,
    tenant_id: UUID,
    access_id: UUID,
    what: str,
    value: str,
    now: datetime,
) -> None:
    """A customer's own change of their home network, in the same device setup
    as their Wi-Fi. Whoever calls this has made sure the device is theirs."""
    spec, checked = CUSTOMER_LAN[what]
    said = checked(value)
    if what in ("pool_start", "pool_end"):
        _inside_home(db, tenant_id, access_id, what, said)
    _customer_values(
        db,
        tenant_id,
        access_id,
        [(spec, said)],
        now,
        "changing the home network",
    )
    db.flush()


def customer_lan_set(
    db: Session, *, tenant_id: UUID, access_id: UUID, what: str
) -> bool:
    held = {s.path: s for s in _secrets(db, tenant_id, access_id)}
    return any(
        path in held and held[path].value_secret_sealed is not None
        for path in _paths(db, tenant_id, CUSTOMER_LAN[what][0])
    )


def lan_outside(db: Session, scope: Any, ids: Any, viewer: object) -> dict[UUID, str]:
    """For the list and the page: a home network address recorded before these
    ranges were asked for. It stays as it is until a person changes it."""
    paths = {
        path
        for what in ("address", "pool_start", "pool_end")
        for path in _paths(db, scope.tenant_id, CUSTOMER_LAN[what][0])
    }
    if not paths:
        return {}
    said: dict[UUID, str] = {}
    for row in db.scalars(
        select(DeviceSecret).where(
            DeviceSecret.tenant_id == scope.tenant_id,
            DeviceSecret.access_id.in_(list(ids)),
            DeviceSecret.path.in_(paths),
        )
    ):
        value = open_secret_of(row, "value_secret_sealed")
        try:
            outside = value is not None and not _at_home(ipaddress.IPv4Address(value))
        except ValueError:
            outside = True
        if outside:
            said[row.access_id] = (
                "an address outside the private home ranges is recorded"
            )
    return said


def customer_wifi_view(
    db: Session, *, tenant_id: UUID, access_id: UUID
) -> dict[str, Any]:
    """The name the customer chose, and whether a key is set. The key itself is
    not given back."""
    held = {s.path: s for s in _secrets(db, tenant_id, access_id)}
    name = next(
        (
            open_secret_of(held[path], "value_secret_sealed")
            for path in _paths(db, tenant_id, settings.WIFI_NAME_PARAMETERS)
            if path in held
        ),
        None,
    )
    key_set = any(
        path in held and held[path].value_secret_sealed is not None
        for path in _paths(db, tenant_id, settings.WIFI_KEY_PARAMETERS)
    )
    return {"name": name, "key_set": key_set}


def carry_wifi(
    db: Session, *, tenant_id: UUID, old_ref: str, new_ref: str, now: datetime
) -> None:
    """A swapped device gets the Wi-Fi name and key the old one was given here.
    Nothing already set on the new one is changed, and it is sent, and approved,
    as any change of a device value."""
    old = _by_ref(db, tenant_id, old_ref)
    if old is None:
        return
    paths = {
        path
        for spec in (
            settings.WIFI_NAME_PARAMETERS,
            settings.WIFI_KEY_PARAMETERS,
            *(spec for spec, _ in CUSTOMER_LAN.values()),
        )
        for path in _paths(db, tenant_id, spec)
    }
    held = [s for s in _secrets(db, tenant_id, old.id) if s.path in paths]
    if not held:
        return
    new = _by_ref(db, tenant_id, new_ref) or _unreached(db, tenant_id, new_ref)
    db.flush()
    there = {s.path for s in _secrets(db, tenant_id, new.id)}
    for row in held:
        value = open_secret_of(row, "value_secret_sealed")
        if row.path in there or value is None or row.held_why:
            continue
        made = DeviceSecret(
            id=uuid4(), tenant_id=tenant_id, access_id=new.id, path=row.path
        )
        put_secret(made, "value_secret_sealed", value)
        made.changed_at = now
        db.add(made)
    db.flush()


def _want_secrets(db: Session, tenant_id: UUID, now: datetime) -> set[UUID]:
    """Parts of devices with a sealed value not yet taken: they are to be
    looked at."""
    due: set[UUID] = set()
    for row in db.scalars(
        select(DeviceSecret)
        .where(DeviceSecret.tenant_id == tenant_id)
        .order_by(DeviceSecret.access_id)
    ):
        if row.held_why or mark_of(row) in (None, row.sent):
            continue
        access = _one(db, tenant_id, DeviceAccess, row.access_id)
        if row.given_account and row.given_account != access.account_id:
            row.held_why = HOLDER
            continue
        # nothing reaches it yet: kept until a connection is named
        if access.custody is not Custody.OK or kinds.of(access.device_type).vacant:
            continue
        routed = kinds.of(access.device_type).router
        name = row_field(row.path) if routed else CONFIGURATION
        section = db.scalar(
            select(DeviceSection).where(
                DeviceSection.tenant_id == tenant_id,
                DeviceSection.access_id == access.id,
                DeviceSection.section == name,
            )
        )
        if routed:
            # a password of a row nobody wishes for goes nowhere
            if section is None or not section.wanted:
                continue
        else:
            if section is None:
                section = DeviceSection(
                    id=uuid4(),
                    tenant_id=tenant_id,
                    access_id=access.id,
                    section=CONFIGURATION,
                    writer="pon_access",
                    wanted="",
                    wanted_by="device values",
                    wanted_at=now,
                )
                db.add(section)
            if not section.wanted:
                section.wanted = json.dumps({"parameters": {}})
                section.wanted_at = now
        if row.path not in (section.difference or ""):
            section.look_asked = True
        db.flush()
        due.add(section.id)
    return due


# ── a device leaving its holder ─────────────────────────────────────────────


#: Said wherever a name fits several records and none of them exactly.
AMBIGUOUS: Final = (
    "more than one device record differs from this name only in capitals: "
    "a person has to put them right first"
)


def access_of(
    db: Session, tenant_id: UUID, device_ref: str, *, lock: bool = False
) -> DeviceAccess | None:
    """The record of the device so named: the exact spelling first, else the
    only one that differs in capitals. Several: refused, never guessed."""
    query = select(DeviceAccess).where(
        DeviceAccess.tenant_id == tenant_id,
        func.upper(func.trim(DeviceAccess.device_ref)) == normalize_serial(device_ref),
    )
    rows = db.scalars(query.with_for_update() if lock else query).all()
    for row in rows:
        if row.device_ref == device_ref:
            return row
    if len(rows) > 1:
        raise DeviceError(AMBIGUOUS)
    return rows[0] if rows else None


def _by_ref(db: Session, tenant_id: UUID, device_ref: str) -> DeviceAccess | None:
    return access_of(db, tenant_id, device_ref, lock=True)


def _sections(db: Session, tenant_id: UUID, access_id: UUID) -> list[DeviceSection]:
    return list(
        db.scalars(
            select(DeviceSection)
            .where(
                DeviceSection.tenant_id == tenant_id,
                DeviceSection.access_id == access_id,
            )
            .with_for_update()
        )
    )


def _stop_sending(
    db: Session,
    carrier: Carrier | None,
    tenant_id: UUID,
    access_id: UUID,
) -> None:
    """What was not sent is void; what waits is asked back."""
    for change in db.scalars(
        select(DeviceChange)
        .where(
            DeviceChange.tenant_id == tenant_id,
            DeviceChange.access_id == access_id,
            DeviceChange.state.in_(OPEN_STATES),
        )
        .with_for_update()
    ):
        if change.state in (ChangeStatus.APPROVAL, ChangeStatus.APPROVED):
            move_change(change, ChangeStatus.CANCELLED, reasons.said("device_released"))
            if change.rollout_id is not None and change.position == 0:
                _failed(db, tenant_id, change)
        elif change.state is ChangeStatus.WAITING and carrier is not None:
            carrier.withdraw(db, tenant_id, str(change.operation_ref))


def _clear_wishes(db: Session, tenant_id: UUID, access_id: UUID) -> None:
    for row in _secrets(db, tenant_id, access_id):
        db.delete(row)
    for part in _sections(db, tenant_id, access_id):
        part.wanted = ""
        part.applied = None
        part.seen = part.seen_at = part.difference = None
        part.look_asked = False
        part.look_failed = None


def _unreached(db: Session, tenant_id: UUID, device_ref: str) -> DeviceAccess:
    """A record for a device no connection reaches yet; ``attach`` gives it one."""
    access = DeviceAccess(
        id=uuid4(),
        tenant_id=tenant_id,
        device_ref=device_ref.strip(),
        device_type=kinds.VACANT,
        connection="",
        custody=Custody.OK,
    )
    db.add(access)
    return access


def _cause() -> str:
    """The cause the status steps follow. A rule presses a command of the road,
    which holds the step open by itself; a rule follows no cause."""
    return "" if under_a_rule() else "network_run"


#: The step of each move of custody, by where the device goes.
_CUSTODY_STEPS: Final = {
    "off_service": "taken_off",
    "clearing": "taken_back",
    "ok": "reset_confirmed",
    "to_look_at": "needs_a_look",
}


def _custody(
    db: Session,
    access: DeviceAccess,
    to: Custody,
    why: str,
    *,
    at: datetime,
    whose: str | None = None,
) -> None:
    """Where the device goes: the line in its custody history, then the status
    by its declared step."""
    # here, not at the top: the manifest imports this module
    from dotmac_network_control.manifest import module

    back = access.custody is Custody.OFF_SERVICE and to is Custody.OK
    step = "handed_back" if back else _CUSTODY_STEPS.get(to.value)
    custody_events.moved(db, access, access.custody, to, at=at, why=why, whose=whose)
    with acting(db, module, DeviceAccess, step, cause=_cause()):
        access.custody = to


#: The step of each move of a change, by the status it goes to.
_CHANGE_STEPS: Final = {
    "waiting": "sent",
    "done": "done",
    "refused": "refused",
    "not_sent": "not_sent",
    "unknown": "answer_lost",
    "cancelled": "cancelled_by_system",
}


def move_change(
    change: DeviceChange, status: ChangeStatus, why: str | None = None
) -> None:
    """A change moves by its declared step; ``why`` is what its row says."""
    # here, not at the top: the manifest imports this module
    from dotmac_network_control.manifest import module

    db = object_session(change)
    assert db is not None
    step = _CHANGE_STEPS.get(status.value)
    with acting(db, module, DeviceChange, step, cause=_cause()):
        change.state = status
        if why is not None:
            change.reason = why
    if status in (ChangeStatus.REFUSED, ChangeStatus.NOT_SENT):
        _not_taken(db, change, REFUSED if status is ChangeStatus.REFUSED else KEPT)


def release(
    db: Session,
    carrier: Carrier | None,
    *,
    tenant_id: UUID,
    device_ref: str,
    holder: str,
    now: datetime,
) -> None:
    """Taken off a service. Nothing is reset or cleared, so a mistake can be
    put right; nothing more is sent and nobody else gets it."""
    # not reached by any connection, it is still not free to hand out
    access = _by_ref(db, tenant_id, device_ref) or _unreached(db, tenant_id, device_ref)
    if access.custody is not Custody.OK:
        return
    _stop_sending(db, carrier, tenant_id, access.id)
    _custody(
        db,
        access,
        Custody.OFF_SERVICE,
        "taken off a service",
        at=now,
        whose=holder,
    )
    access.account_id = None
    access.held_for = holder
    access.custody_because = None
    access.custody_since = now
    db.flush()


def receive(db: Session, *, tenant_id: UUID, device_ref: str, now: datetime) -> None:
    """Recorded as received back. The job clears its wishes, resets it and
    confirms that."""
    access = _by_ref(db, tenant_id, device_ref)
    if access is None or access.custody is Custody.OK:
        raise DeviceError("this device was not taken off service")
    if access.custody is Custody.OFF_SERVICE:
        mark_received(access, now)
        _custody(db, access, Custody.CLEARING, "received back", at=now)
        db.flush()


def mark_received(access: DeviceAccess, now: datetime) -> None:
    """What receiving sets besides the status. It is always to be reset."""
    access.reset_due = True
    access.reset_ref = access.custody_because = None
    access.custody_since = now


def account_of(db: Session, tenant_id: UUID, service_ref: str) -> UUID | None:
    """The customer account of a service, from whoever keeps services. Nobody
    installed to say it: no account, so no customer sees the device."""
    try:
        entries = active_contributions(SERVICE_ACCOUNT)
    except ContributionError:
        return None
    for entry in entries:
        found = entry.target(  # type: ignore[attr-defined]
            db, tenant_id, service_ref
        )
        if found is not None:
            return found  # type: ignore[no-any-return]
    return None


def correct(
    db: Session,
    carrier: Carrier | None,
    *,
    tenant_id: UUID,
    device_ref: str,
    holder: str,
) -> None:
    """It was recorded against the wrong customer: ``holder`` is the right
    service. What was wished for the other is cleared and nothing is reset."""
    account_id = account_of(db, tenant_id, holder)
    access = _by_ref(db, tenant_id, device_ref)
    if access is None:
        if account_id is None:
            return
        access = _unreached(db, tenant_id, device_ref)
    if access.custody is not Custody.OK:
        raise DeviceError("this device is not in service")
    _stop_sending(db, carrier, tenant_id, access.id)
    _clear_wishes(db, tenant_id, access.id)
    access.account_id = account_id
    db.flush()


def hand_to(
    db: Session,
    *,
    tenant_id: UUID,
    device_ref: str,
    holder: str,
    now: datetime,
) -> bool:
    """Whether it may go to ``holder``, the service: it is clear, or it goes back
    to whoever it was only taken off service from."""
    account_id = account_of(db, tenant_id, holder)
    access = _by_ref(db, tenant_id, device_ref)
    if access is None:
        if account_id is None:
            return True
        access = _unreached(db, tenant_id, device_ref)
    if access.custody is Custody.OK:
        access.account_id = account_id
        db.flush()
        return True
    if access.custody is not Custody.OFF_SERVICE or access.held_for != holder:
        return False
    _custody(
        db,
        access,
        Custody.OK,
        "given back to the same service",
        at=now,
        whose=holder,
    )
    access.account_id = account_id
    access.held_for = access.custody_since = None
    for part in _sections(db, tenant_id, access.id):
        if part.wanted:
            part.wanted_at = now
            part.look_asked = True
    db.flush()
    return True


def custody_of(
    db: Session, tenant_id: UUID, device_refs: Sequence[str]
) -> dict[str, str]:
    refs = {ref.strip().upper() for ref in device_refs}
    ref = func.upper(DeviceAccess.device_ref)
    rows = db.execute(
        select(ref, DeviceAccess.custody).where(
            DeviceAccess.tenant_id == tenant_id, ref.in_(refs)
        )
    )
    return {found: str(getattr(state, "value", state)) for found, state in rows}


def access_id_of(db: Session, tenant_id: UUID, device_ref: str) -> UUID | None:
    access = _by_ref(db, tenant_id, device_ref)
    return None if access is None else access.id


def waiting_for_a_person(db: Session, tenant_id: UUID, device_ref: str) -> UUID | None:
    access = _by_ref(db, tenant_id, device_ref)
    if access is None or access.custody is not Custody.TO_LOOK_AT:
        return None
    return access.id


def _look_at(
    open_session: OpenSession, tenant_id: UUID, access_id: UUID, why: str
) -> None:
    with open_session() as db:
        access = _one(db, tenant_id, DeviceAccess, access_id)
        if access.custody is Custody.CLEARING:
            _to_look_at(db, access, why)
            access.custody_because = why
            access.reset_ref = None


def _to_look_at(db: Session, access: DeviceAccess, why: str) -> None:
    _custody(db, access, Custody.TO_LOOK_AT, why, at=datetime.now(UTC))


def confirm_cleared(
    open_session: OpenSession,
    carrier: Carrier,
    tenant_id: UUID,
    access_id: UUID,
) -> None:
    """Hand a device out again only once nothing is waiting for it and it has
    been reset. Anything that can't be confirmed leaves it to look at."""
    with open_session() as db:
        access = _one(db, tenant_id, DeviceAccess, access_id)
        if access.custody is not Custody.CLEARING:
            return
        if access.held_for is not None:
            # once: an end of access asked for later is kept
            _clear_wishes(db, tenant_id, access_id)
            access.held_for = None
            db.flush()
        unfinished = list(
            db.scalars(
                select(DeviceChange).where(
                    DeviceChange.tenant_id == tenant_id,
                    DeviceChange.access_id == access_id,
                    DeviceChange.state.in_(OPEN_STATES),
                )
            )
        )
        for change in unfinished:
            if change.state is ChangeStatus.WAITING:
                carrier.withdraw(db, tenant_id, str(change.operation_ref))
        connection, remote = access.connection, access.remote_ref
        acs = kinds.of(access.device_type).home
        due, reset_ref = access.reset_due, access.reset_ref
        since = access.custody_since
        probe = str(_setting(db, tenant_id, settings.RESET_PROBE)).strip()
        states = {change.state for change in unfinished}
        automatic = bool(_setting(db, tenant_id, settings.RESET_ON_RELEASE))
        reset_ended = carrier.outcome(db, tenant_id, reset_ref) if reset_ref else None
    if ChangeStatus.UNKNOWN in states:
        return _look_at(open_session, tenant_id, access_id, "not_withdrawn")
    if states or reset_ended == "waiting":
        return
    if reset_ended is not None:
        if reset_ended != "done":
            return _look_at(open_session, tenant_id, access_id, "reset_failed")
        due = False
    if acs:
        try:
            answer = carrier.read(
                open_session,
                tenant_id,
                connection,
                "acs.task.read.v1",
                {"device": remote},
            )
        except LookupError:
            return _look_at(open_session, tenant_id, access_id, "not_confirmed")
        if any(t.get("name") in _ACS_CHANGES for t in answer.get("tasks", ())):
            return _look_at(open_session, tenant_id, access_id, "task_still_waiting")
    if due:
        if not acs or not probe or not automatic:
            return _look_at(open_session, tenant_id, access_id, "reset_by_hand")
        try:
            found = carrier.read(
                open_session,
                tenant_id,
                connection,
                "acs.device.find.v1",
                {"device": remote},
            )
            marker = found["devices"][0]["last_bootstrap"]
        except (LookupError, KeyError, IndexError):
            return _look_at(open_session, tenant_id, access_id, "not_confirmed")
    with open_session() as db:
        access = _one(db, tenant_id, DeviceAccess, access_id)
        if (
            access.custody is not Custody.CLEARING
            or access.custody_since != since
            or access.reset_ref != reset_ref
        ):
            return
        if not due:
            _custody(db, access, Custody.OK, "cleared", at=datetime.now(UTC))
            access.custody_because = access.reset_ref = None
            access.reset_due = False
            return
        command_id = f"device-reset:{access.id}:{since.isoformat() if since else ''}"
        if sending.gate(
            db, tenant_id, connection, "acs.device.factory_reset.v1", command_id
        ):
            _to_look_at(db, access, "reset_not_sent")
            access.custody_because = "reset_not_sent"
            return
        try:
            access.reset_ref = carrier.send(
                db,
                tenant_id,
                connection,
                "acs.device.factory_reset.v1",
                "device.factory_reset",
                {"device": remote, "expect_marker": marker, "probe": probe},
                command_id,
            )
        except ValueError:
            _to_look_at(db, access, "reset_not_sent")
            access.custody_because = "reset_not_sent"


def _olt_stopped(db: Session, tenant_id: UUID, access_id: UUID) -> bool:
    last = db.scalar(
        select(DeviceChange.state)
        .join(DeviceSection, DeviceSection.id == DeviceChange.section_id)
        .where(
            DeviceChange.tenant_id == tenant_id,
            DeviceChange.access_id == access_id,
            DeviceSection.section.startswith("olt_ont:"),
        )
        .order_by(DeviceChange.before_at.desc())
        .limit(1)
    )
    return last in (ChangeStatus.REFUSED, ChangeStatus.NOT_SENT)


# ── one run of the job ──────────────────────────────────────────────────────


def retry_wait(
    db: Session, tenant_id: UUID, section_id: UUID, since: datetime
) -> timedelta:
    """Doubled with each try that came to nothing, up to the longest."""
    tries = db.scalar(
        select(func.count())
        .select_from(DeviceChange)
        .where(
            DeviceChange.tenant_id == tenant_id,
            DeviceChange.section_id == section_id,
            DeviceChange.state.in_((ChangeStatus.NOT_SENT, ChangeStatus.REFUSED)),
            DeviceChange.before_at >= since,
        )
    )
    first = int(_setting(db, tenant_id, settings.RETRY_FIRST_MINUTES))
    longest = int(_setting(db, tenant_id, settings.RETRY_LONGEST_MINUTES))
    doubled = first * 2 ** min(max(int(tries or 0) - 1, 0), 20)
    return timedelta(minutes=min(doubled, longest))


def _to_plan(db: Session, tenant_id: UUID, which: Any) -> list[tuple[UUID, UUID]]:
    """What differs, who paid first and then the oldest wish."""
    rows = db.scalars(
        select(DeviceSection)
        .where(DeviceSection.tenant_id == tenant_id, which)
        .order_by(DeviceSection.wanted_at, DeviceSection.id)
    ).all()
    return [
        (row.id, row.access_id)
        for row in sorted(rows, key=lambda row: not sending.restores(row))
    ]


def run_devices(
    open_session: OpenSession,
    carrier: Carrier,
    tenant_id: UUID,
    now: datetime,
    *,
    closing_only: bool = False,
) -> dict[str, int]:
    """``closing_only``: with this module off, only access from outside is shut
    or shortened; nothing else is looked at, planned or sent."""
    counts = {"followed": 0, "looked": 0, "planned": 0, "sent": 0, "restarted": 0}
    remote = DeviceSection.section == "remote_access"
    if not closing_only:
        counts["restarted"] = run_restarts(open_session, carrier, tenant_id, now)
        with open_session() as db:
            page = {
                "company": str(
                    _setting(db, tenant_id, settings.NONPAYMENT_FORM)
                ).strip(),
                "listed": str(
                    _setting(db, tenant_id, settings.MESSAGE_PAGE_LIST)
                ).strip(),
                "valid": _page_valid(db, tenant_id),
            }
        message_page.check_routers(
            open_session, carrier, tenant_id, now=now, most=BATCH, **page
        )
        with open_session() as db:
            used = _sign_in_connections(db, tenant_id)
        message_page.read_clients(
            open_session,
            carrier,
            tenant_id,
            company=page["company"],
            connections=used,
            valid=page["valid"],
            now=now,
        )
        with open_session() as db:
            message_page.note_seen(db, tenant_id, _seen_since(db, tenant_id, now), now)
            decide_message_page(db, tenant_id, now)
        with open_session() as db:
            step_move(db, tenant_id, now)
        with open_session() as db:
            moving = move_connections(db, tenant_id)
            valid = _page_valid(db, tenant_id)
        if moving:
            message_page.read_clients(
                open_session,
                carrier,
                tenant_id,
                company="",
                connections=moving,
                valid=valid,
                now=now,
                always=True,
            )
            with open_session() as db:
                move_on(db, tenant_id, now)
    with open_session() as db:
        end_broken_pairs(db, tenant_id)
        automatic = bool(_setting(db, tenant_id, settings.AUTOMATIC_REPAIR))
        waiting = list(
            db.scalars(
                select(DeviceChange.id)
                .where(
                    DeviceChange.tenant_id == tenant_id,
                    DeviceChange.state.in_(
                        (ChangeStatus.WAITING, ChangeStatus.UNKNOWN)
                    ),
                )
                .where(
                    # also another change there: it holds the device's one place
                    DeviceChange.access_id.in_(
                        select(DeviceSection.access_id).where(remote)
                    )
                    if closing_only
                    else true()
                )
                .limit(BATCH)
            )
        )
    for change_id in waiting:
        follow(open_session, carrier, tenant_id, change_id, now)
        counts["followed"] += 1
    if not closing_only:
        with open_session() as db:
            end_reported_late(db, tenant_id, now)
    with open_session() as db:
        clearing = list(
            db.scalars(
                select(DeviceAccess.id)
                .where(
                    DeviceAccess.tenant_id == tenant_id,
                    DeviceAccess.custody == Custody.CLEARING,
                )
                .limit(BATCH)
            )
        )
    sealed: list[UUID] = []
    if not closing_only:
        for access_id in clearing:
            confirm_cleared(open_session, carrier, tenant_id, access_id)
        with open_session() as db:
            sending.work_out_again(db, tenant_id)
            sending.count_waiting(db, tenant_id)
        with open_session() as db:
            sealed = _want_secrets(db, tenant_id, now)
    with open_session() as db:
        wanted = DeviceSection.look_asked.is_(True)
        if automatic:
            stale = now - timedelta(hours=1)
            wanted = wanted | (DeviceSection.seen_at < stale)
        if closing_only:
            wanted = wanted & remote
        asked = list(
            db.scalars(
                select(DeviceSection.id)
                .where(DeviceSection.tenant_id == tenant_id, wanted)
                .limit(BATCH)
            )
        )
    for section_id in asked:
        counts["looked"] += look(open_session, carrier, tenant_id, section_id, now)
    with open_session() as db:
        # access from outside is a person's act already; anything else is
        # planned here only when the settings say so
        which = DeviceSection.difference != ""
        if not automatic:
            own = DeviceSection.id.in_(sealed)
            always = (DeviceSection.section == "remote_access") | (
                DeviceSection.section.startswith(LOGIN)
            )
            which = which & (always | own)
        # a preset is sent as its own group change and no other way
        which = which & ~DeviceSection.section.startswith("preset:")
        which = which & ~_peer_waiting()
        if closing_only:
            which = which & DeviceSection.id.in_(_taking_away(db, tenant_id))
        differing = _to_plan(db, tenant_id, which)
    for section_id, access_id in differing:
        with open_session() as db:
            if counts["planned"] >= BATCH:
                break
            wish = _one(db, tenant_id, DeviceSection, section_id)
            closes = wish.section == "remote_access" and _takes_away(wish)
            held_by = open_change(db, tenant_id, access_id, closes)
            if closes:
                if _on_its_way(db, tenant_id, access_id):
                    continue
                # an earlier closing whose answer was lost is tried again below
                if held_by is not None and held_by.state is not ChangeStatus.UNKNOWN:
                    continue
            elif held_by is not None:
                continue
            access = _one(db, tenant_id, DeviceAccess, access_id)
            if kinds.of(access.device_type).sign_in:
                part = _one(db, tenant_id, DeviceSection, section_id)
                found = sending.policy(db, tenant_id, access.connection)
                if sending.why_not(db, access, part) or (
                    found is not None
                    and found.stopped_at is not None
                    and (
                        found.stopped_why == sending.BY_PERSON
                        or not sending.restores(part)
                    )
                ):
                    continue
            wished_at = _one(db, tenant_id, DeviceSection, section_id).wanted_at
            for row in _secrets(db, tenant_id, access_id):
                if row.changed_at and _aware(row.changed_at) > _aware(wished_at):
                    wished_at = row.changed_at
            last = db.execute(
                select(
                    DeviceChange.state,
                    DeviceChange.before_at,
                    DeviceChange.rollout_id,
                    DeviceChange.reason,
                )
                .where(
                    DeviceChange.tenant_id == tenant_id,
                    DeviceChange.section_id == section_id,
                )
                .order_by(DeviceChange.before_at.desc())
                .limit(1)
            ).first()
            # after a failed change on an OLT nothing more is planned by itself
            if _olt_stopped(db, tenant_id, access_id):
                continue
            # A change that was not sent never stands in the way of its wish,
            # and a login the server refused is tried again, each after a
            # longer wait. Any other failure of the same wish is for a person.
            if (
                last is not None
                and last[0] is not ChangeStatus.DONE
                and last[3] not in {reasons.said(why) for why in _REPLACED}
                and _aware(last[1]) >= _aware(wished_at)
            ):
                part = _one(db, tenant_id, DeviceSection, section_id)
                again = last[2] is None and (
                    last[0] is ChangeStatus.NOT_SENT
                    or (last[0] is ChangeStatus.REFUSED and part.section == LOGIN)
                    # taking access from outside away is tried again by itself
                    or (
                        last[0] in (ChangeStatus.REFUSED, ChangeStatus.UNKNOWN)
                        and part.section == "remote_access"
                        and _takes_away(part)
                    )
                )
                if not again or now - _aware(last[1]) < retry_wait(
                    db, tenant_id, section_id, wished_at
                ):
                    continue
                valid = int(_setting(db, tenant_id, settings.LOOK_MINUTES))
                if part.seen_at is None or now - _aware(part.seen_at) > timedelta(
                    minutes=valid
                ):
                    part.look_asked = True
                    continue
            if closes and held_by is not None:
                move_change(held_by, ChangeStatus.REFUSED, reasons.said("answer_lost"))
                _failed(db, tenant_id, held_by)
                db.flush()
            try:
                plan_change(
                    db,
                    tenant_id=tenant_id,
                    section_id=section_id,
                    requested_by="automatic",
                    now=now,
                )
                counts["planned"] += 1
            except (DeviceError, SectionError):
                continue
    with open_session() as db:
        approved = db.execute(
            select(
                DeviceChange.id,
                DeviceChange.harm,
                DeviceAccess.device_type,
                DeviceAccess.connection,
            )
            .join(DeviceAccess, DeviceAccess.id == DeviceChange.access_id)
            .where(
                DeviceChange.tenant_id == tenant_id,
                DeviceChange.state == ChangeStatus.APPROVED,
                DeviceChange.section_id.in_(_taking_away(db, tenant_id))
                if closing_only
                else true(),
            )
            # who paid goes first, then whoever has waited longest
            .order_by(
                case((DeviceChange.harm == sending.RESTORE, 0), else_=1),
                DeviceChange.rollout_id,
                DeviceChange.position,
                DeviceChange.before_at,
            )
            .limit(BATCH)
        ).all()
        pending: dict[str, int] = {}
        for _, harm, device_type, connection in approved:
            if kinds.of(device_type).sign_in and harm not in ("", sending.RESTORE):
                pending[connection] = pending.get(connection, 0) + 1
        sending.stop_if_over(db, tenant_id, pending)
        per_run = int(_setting(db, tenant_id, settings.CHANGES_PER_RUN))
    logins = 0
    for change_id, harm, device_type, _ in approved:
        counted = kinds.of(device_type).sign_in and harm != sending.RESTORE
        if counted and logins >= per_run:
            continue
        with open_session() as db:
            sent = send(db, carrier, tenant_id=tenant_id, change_id=change_id)
        counts["sent"] += sent
        logins += counted and sent
    if not closing_only:
        counts["saved"] = olt_writes.run(open_session, carrier, tenant_id, now)
    return counts
