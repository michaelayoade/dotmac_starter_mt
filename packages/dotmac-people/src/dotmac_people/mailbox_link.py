"""Composed beside the integrator: the work mailbox of somebody who joins.

A record of our own is saved before the mail server is asked, and only the
server's answer makes a box ours. The person sets the first password by a link
to their private address, once. The box closes after the sign-in here has
closed, from the event People tells then, and is tried until it is closed;
switching this off stops making mailboxes, never closing them.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_integration import (
    IntegratorCarrier,
    bindings,
    current_revision,
    equipment,
    installations,
    operations_of,
    request_provision_cancel,
)
from dotmac_kernel.access_links import (
    HeldAddress,
    LinkAct,
    LinkDone,
    LinkError,
    LinkPurpose,
    LinkRefused,
    end_links,
    make_link,
)
from dotmac_kernel.contributions import Contribution, Partner, active_contributions
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.jobs import JobOutcome, JobSpec
from dotmac_kernel.messaging.relay import ClaimedEvent
from dotmac_kernel.models import Party, PartyPerson
from dotmac_kernel.module_choice import applied_off
from dotmac_kernel.modules import EventHandlerSpec, ModuleManifest
from dotmac_kernel.notice_road import raise_notice
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.role_rights import current_staff
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import BY_EMPLOYER, ways_seen
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_people import mailbox, work
from dotmac_people.leaving import (
    ADDRESS_RECORDED,
    HIRED_HERE,
    NEW_PERSON,
    HiredHere,
)
from dotmac_people.mail_contract import CONTRACTS
from dotmac_people.models import Employee, WorkMailbox
from dotmac_people.service import HIRED, LEFT
from dotmac_people.settings import FINAL_PAPERS_ADDRESS

_LOG = logging.getLogger(__name__)
CAPABILITY: Final = "mail.account.v1"
_CHOOSE_CODES: Final = (
    "address_taken",
    "reserved_name",
    "other_domain",
    "bad_address",
    "no_name",
)
#: Answers after which the password is certainly not set.
_NOT_SET: Final = (
    "password_refused",
    "password_missing",
    "box_closed",
    "not_ours",
    "invalid_step",
)
_PAUSE: Final = timedelta(hours=1)


_AREA: Final = SettingDomain("people_mailbox")


def _setting(
    key: str, kind: SettingValueType, default: Any, label: str, **more: Any
) -> SettingSpec[Any]:
    return SettingSpec(
        domain=_AREA,
        key=key,
        value_type=kind,
        default=default,
        label=label,
        description=label,
        **more,
    )


MAKE: Final = _setting(
    "work_mailboxes", SettingValueType.boolean, False, "Make work mailboxes"
)
PATTERN: Final = _setting(
    "work_mailbox_pattern",
    SettingValueType.string,
    "first.last",
    "Address of a new mailbox, where HR gave none",
    allowed={"first.last", "flast", "first"},
)
DAYS_BEFORE: Final = _setting(
    "work_mailbox_link_days_before",
    SettingValueType.integer,
    0,
    "Send the password link this many days before the first day",
    min_value=0,
    max_value=30,
)
SHORTEST: Final = _setting(
    "work_mailbox_password_length",
    SettingValueType.integer,
    12,
    "Shortest first password",
    min_value=8,
    max_value=64,
)
TELL_AFTER: Final = _setting(
    "work_mailbox_tell_after_hours",
    SettingValueType.integer,
    24,
    "Tell an administrator when a mailbox is still not closed after (hours)",
    min_value=1,
    max_value=168,
)
_SETTINGS: Final = (MAKE, PATTERN, DAYS_BEFORE, SHORTEST, TELL_AFTER)
register_specs(list(_SETTINGS))


def _on(db: Session, tenant_id: UUID) -> bool:
    return bool(resolve(db, MAKE, tenant_id=tenant_id))


#: Why the integrator sends nothing.
OFF: Final = "not sent: work mailboxes are off"
UNKNOWN: Final = "not sent: no mailbox asks for this"
_ASKED: Final = re.compile(r"dotmac-[0-9a-f]{32}:(make|first_password|suspend):[0-9]+")


def may_send(
    db: Session, tenant_id: UUID, connection: str, capability_id: str, command_id: str
) -> str:
    """Asked as a request is queued and again as the mail server is about to be
    asked: why not, or "". Closing a box is never held back; it takes access away."""
    asked = _ASKED.fullmatch(command_id)
    if capability_id != CAPABILITY or asked is None:
        return UNKNOWN
    if asked[1] == "suspend":
        return ""
    # a module it needs is off: its owed work still runs, and only closes
    if applied_off() & {module.code, *module.joins}:
        return OFF
    return "" if _on(db, tenant_id) else OFF


def _mark(row: WorkMailbox) -> str:
    return f"dotmac-{row.id.hex}"


def _connection(db: Session, tenant_id: UUID) -> tuple[str, str] | None:
    """``(name, domain)`` of the one connection that makes mailboxes."""
    installation, binding = installations(tenant_id), bindings(tenant_id)
    found = db.scalars(
        sa.select(installation)
        .join(binding, binding.installation_id == installation.id)
        .where(
            installation.tenant_id == tenant_id,
            binding.capability_id == CAPABILITY,
            binding.state == "enabled",
        )
    ).all()
    if len(found) != 1:
        return None
    revision = current_revision(db, found[0])
    config = {} if revision is None else dict(revision.config_json or {})
    domain = str(config.get("domain") or "").strip().lower()
    return (str(found[0].name), domain) if domain else None


def _send(
    db: Session,
    row: WorkMailbox,
    connection: str,
    operation: str,
    *,
    name: str = "",
    password: str = "",
) -> str:
    """Queued in this save; the reference of the operation."""
    step: dict[str, object] = {"address": row.address, "mark": _mark(row)}
    if name:
        step["name"] = name
    if password:
        step["password"] = {"secret": "password"}
    return IntegratorCarrier().send(
        db,
        row.tenant_id,
        connection,
        CAPABILITY,
        operation,
        step,
        f"{_mark(row)}:{operation}:{row.attempt}",
        {"password": password} if password else None,
    )


def _outcome(db: Session, row: WorkMailbox, ref: str) -> tuple[str, str]:
    carrier = IntegratorCarrier()
    said = carrier.outcome(db, row.tenant_id, ref)
    why = "" if said == "waiting" else carrier.why(db, row.tenant_id, ref)
    return said, why[:40]


def _withdraw(db: Session, row: WorkMailbox, ref: str) -> None:
    held = db.get(operations_of(row.tenant_id), UUID(ref))
    if held is not None and held.tenant_id == row.tenant_id:
        request_provision_cancel(db, held, reason="they have left")


# ── addresses ──────────────────────────────────────────────────────────────


def _emails(db: Session, tenant_id: UUID, party_id: UUID) -> list[tuple[str, str]]:
    """``(address, who confirmed it)`` of their active e-mail contacts."""
    ways = ways_seen(tenant_id).subquery()
    return [
        (str(value).lower(), str(source or ""))
        for value, source in db.execute(
            select(ways.c.value, ways.c.confirmed_by).where(
                ways.c.party_id == party_id, ways.c.channel == "email"
            )
        )
    ]


def private_of(
    stored: str | None, emails: list[tuple[str, str]], domain: str, work_address: str
) -> str:
    """Where the first password's link may go: never an address in the mail
    domain, nor one the employer recorded. By itself only the one given at
    hiring (``stored``; "" is none given). ``stored`` None is after HR's press:
    the only one on record then, and with several none."""
    found = sorted(
        {
            address
            for address, source in emails
            if source != BY_EMPLOYER
            and not address.endswith(f"@{domain}")
            and address != work_address
        }
    )
    if stored is not None:
        return stored if stored in found else ""
    return found[0] if len(found) == 1 else ""


def slug(first: str, last: str, pattern: str) -> str:
    def plain(text: str) -> str:
        bare = unicodedata.normalize("NFKD", text).encode("ascii", "ignore")
        return re.sub(r"[^a-z0-9]", "", bare.decode().lower())

    one, two = plain(first), plain(last)
    if not one or not two:
        return ""
    if pattern == "first":
        return one
    return one[0] + two if pattern == "flast" else f"{one}.{two}"


def _anothers(db: Session, tenant_id: UUID, address: str, party_id: UUID) -> bool:
    """Another person here signs in with it or has it as a contact."""
    signs = select(Party.id).where(
        Party.tenant_id == tenant_id, Party.email == address, Party.id != party_id
    )
    ways = ways_seen(tenant_id).subquery()
    has = select(ways.c.id).where(
        ways.c.value == address,
        ways.c.channel == "email",
        ways.c.party_id != party_id,
    )
    return db.scalar(signs.limit(1)) is not None or (
        db.scalar(has.limit(1)) is not None
    )


# ── the record is made ─────────────────────────────────────────────────────


def _record(
    db: Session,
    employee: Employee,
    *,
    work_address: str,
    private_address: str | None,
    asked_by: UUID | None,
) -> None:
    taken = bool(work_address) and mailbox.taken_here(
        db, employee.tenant_id, work_address, employee.id
    )
    row = WorkMailbox(
        tenant_id=employee.tenant_id,
        employee_id=employee.id,
        address=None if taken else work_address or None,
        private_address=private_address,
        asked_by=asked_by,
        state="asked",
        said="",
        since=datetime.now(UTC),
    )
    db.add(row)
    db.flush()
    if taken:
        # born asked, as every mailbox; then the move that asks for another
        _set(row, "choose", "address_taken")
        db.flush()
    mailbox.note(db, row, "people.work_mailbox.asked", asked_by)


def hired_here(
    ctx: Any,
    employee_id: UUID,
    contact: str,
    work_email: str,
    their_mailbox: bool,
) -> None:
    """The hiring press. "It is their work mailbox" means it exists: nothing
    is made."""
    db, tenant_id = ctx.db, ctx.tenant_id
    if their_mailbox or not _on(db, tenant_id):
        return
    employee = db.get(Employee, employee_id)
    if employee is None or mailbox.row_of(db, tenant_id, employee_id) is not None:
        return
    if any(
        source == BY_EMPLOYER for _, source in _emails(db, tenant_id, employee.party_id)
    ):
        return
    given = work_email.strip().lower()
    private = contact.strip().lower() if "@" in contact else ""
    _record(
        db,
        employee,
        work_address=given,
        private_address="" if private == given else private,
        asked_by=UUID(ctx.actor_id),
    )


def heard_hired(event: ClaimedEvent, db: Session) -> None:
    """Hired or taken on again by another road than the form. Held while the
    switch is off."""
    tenant_id = event.tenant_id
    employee = db.get(Employee, UUID(str(event.payload["employee_id"])))
    if employee is None or employee.tenant_id != tenant_id:
        return
    if employee.status in work.ENDED:
        return
    row = mailbox.row_of(db, tenant_id, employee.id, lock=True)
    if row is not None:
        # their own closed box is opened by a person, never by itself
        if row.state == "closed" and not row.box_made:
            _set(row, "asked")
        return
    # people who already work here, brought in from a file, have their mail
    started = str(event.payload.get("start_date") or "")
    if not started or date.fromisoformat(started) < work.day_of(db, tenant_id):
        return
    if any(
        source == BY_EMPLOYER for _, source in _emails(db, tenant_id, employee.party_id)
    ):
        return
    _record(db, employee, work_address="", private_address=None, asked_by=None)


def heard_left(event: ClaimedEvent, db: Session) -> None:
    """Access has ended: the box closes too, whatever the switch says."""
    row = mailbox.row_of(
        db, event.tenant_id, UUID(str(event.payload["employee_id"])), lock=True
    )
    if row is not None:
        _ask_to_close(db, row)


def _ask_to_close(db: Session, row: WorkMailbox) -> None:
    if row.state in ("closing", "closed", "not_closed"):
        return
    end_links(
        db,
        tenant_id=row.tenant_id,
        purpose=mailbox.PURPOSE_CODE,
        record_id=row.employee_id,
    )
    _set(row, "closing")
    row.try_after = row.told_at = None
    db.flush()
    mailbox.note(db, row, "people.work_mailbox.close_asked")


# ── the job ────────────────────────────────────────────────────────────────


def _set(row: WorkMailbox, state: str, said: str = "") -> None:
    if row.state != state:
        row.since = datetime.now(UTC)
    row.state, row.said = state, said


def _later(row: WorkMailbox, said: str, now: datetime) -> None:
    """A new try after a pause: failures retry by themselves."""
    row.operation_ref, row.said = "", said[:40]
    row.attempt += 1
    row.try_after = now + _PAUSE


def _waits(row: WorkMailbox, now: datetime) -> bool:
    held = row.try_after
    return (
        held is not None and (held if held.tzinfo else held.replace(tzinfo=UTC)) > now
    )


def _choose(row: WorkMailbox, why: str) -> None:
    _set(row, "choose", why)
    row.address, row.operation, row.operation_ref = None, "", ""
    row.told_at = None


def _make(db: Session, row: WorkMailbox, employee: Employee, now: datetime) -> None:
    if row.operation_ref:
        outcome, why = _outcome(db, row, row.operation_ref)
        if outcome == "waiting":
            return
        if outcome == "done":
            _set(row, "made")
            row.box_made, row.operation_ref = True, ""
            mailbox.note(db, row, "people.work_mailbox.made", address=str(row.address))
            _write_address(db, row, employee, now)
        elif outcome == "refused" and why in _CHOOSE_CODES:
            _choose(row, why)
        else:
            _later(row, why or outcome, now)
            if why == OFF:  # no failure: asked anew as soon as it is on
                row.said, row.try_after = "switched_off", None
        return
    if not _on(db, row.tenant_id):
        row.said = "switched_off"
        return
    if _waits(row, now):
        return
    found = _connection(db, row.tenant_id)
    if found is None:
        row.said = "no_connection"
        return
    connection, domain = found
    address = row.address
    if address is None:
        person = db.get(PartyPerson, employee.party_id)
        local = (
            ""
            if person is None
            else slug(
                person.first_name,
                person.last_name,
                str(resolve(db, PATTERN, tenant_id=row.tenant_id)),
            )
        )
        if not local:
            _choose(row, "no_name")
            return
        address = f"{local}@{domain}"
    local, _, its = address.partition("@")
    if its != domain:
        _choose(row, "other_domain")
        return
    if local in mailbox.RESERVED:
        _choose(row, "reserved_name")
        return
    # asked before the server is: an address once per company
    if mailbox.taken_here(db, row.tenant_id, address, row.employee_id) or _anothers(
        db, row.tenant_id, address, employee.party_id
    ):
        _choose(row, "address_taken")
        return
    row.address, row.said = address, ""
    db.flush()
    row.operation_ref = _send(
        db, row, connection, "make", name=(employee.employee_name or "")[:254]
    )
    row.operation = "make"


def _write_address(
    db: Session, row: WorkMailbox, employee: Employee, now: datetime
) -> None:
    """A contact of theirs, by the road "It is their work mailbox"; never the
    address they sign in with. A fault here leaves the box made."""
    if row.asked_by is None:
        return
    ctx = SimpleNamespace(
        db=db, tenant_id=row.tenant_id, actor_id=str(row.asked_by), now=now
    )
    try:
        with db.begin_nested():
            for way in _ways():
                way.confirm(ctx, employee.party_id, str(row.address))
                for told in _recorded_roads():
                    told.heard(ctx, employee.id)
    except Exception:
        _LOG.exception("mailbox %s: its address was not written", row.id)


def _ways() -> list[Any]:
    ways = active_contributions(NEW_PERSON)
    return [way for way in ways if getattr(way, "confirm", None)][:1]


def _recorded_roads() -> list[Any]:
    return list(active_contributions(ADDRESS_RECORDED))


def _base(db: Session, tenant_id: UUID) -> str:
    base = str(resolve(db, FINAL_PAPERS_ADDRESS, tenant_id=tenant_id) or "")
    base = base.strip().rstrip("/")
    return base if base.startswith("https://") else ""


def _password(db: Session, row: WorkMailbox, employee: Employee, now: datetime) -> None:
    found = _connection(db, row.tenant_id)
    if found is None:
        row.said = "no_connection"
    elif row.said == "no_connection":
        row.said = ""
    if row.link_ref:
        outcome, why = _outcome(db, row, row.link_ref)
        if outcome == "waiting":
            return
        if outcome == "done":
            row.link = "set"
            happened = "people.work_mailbox.password_set"
        elif outcome == "not_sent" or why in _NOT_SET:
            row.link = "refused"
            happened = "people.work_mailbox.password_refused"
        else:
            row.link = "unsure"
            happened = "people.work_mailbox.password_unsure"
        row.link_ref = ""
        mailbox.note(db, row, happened)
        return
    if row.link != "" or found is None or not _on(db, row.tenant_id):
        return
    held = _held(db, row.tenant_id, employee.id)
    # after HR's press the address of that moment is taken and kept, so that a
    # later change sends nothing
    if row.private_address is None:
        if held is None:
            row.private_address, row.said = "", "no_private_address"
            return
        row.private_address = held.address
    days = int(resolve(db, DAYS_BEFORE, tenant_id=row.tenant_id))
    if work.day_of(db, row.tenant_id) < employee.date_of_joining - timedelta(days):
        return
    base = _base(db, row.tenant_id)
    if not base:
        row.said = "no_web_address"
        return
    if held is None:
        if row.said != "no_private_address":
            row.said = "no_person"  # HR presses; nothing else gets it
        return
    if row.asked_by is None:
        row.said = "no_person"
        return
    try:
        path = make_link(
            db,
            tenant_id=row.tenant_id,
            purpose=mailbox.PURPOSE_CODE,
            record_id=employee.id,
            by=row.asked_by,
        )
    except LinkError:
        row.said = "no_person"  # who asked may not do it any more
        return
    where, _, token = path.partition("#")
    create_dispatch(
        db,
        row.tenant_id,
        idempotency_key=(
            f"mailbox-link:{row.id}:{sha256(token.encode()).hexdigest()[:16]}"
        ),
        on_conflict="return_existing",
        channel="email",
        category="account.access",
        address=held.address,
        subject=_TITLE.default,
        text=(
            f"Your work mailbox is {row.address}. Open this link to choose its "
            "password. You will be asked for a code, sent to this address.\n"
            f"{base}{where}#{{secret}}\n"
        ),
        secret=token,
        secret_until=now + timedelta(hours=_PURPOSE.hours),
        template_provenance="people:mailbox",
    )
    row.link, row.said = "link_sent", ""
    mailbox.note(db, row, "people.work_mailbox.link_sent")


def _close(db: Session, row: WorkMailbox, now: datetime) -> None:
    """Until the box is closed. Nothing is deleted."""
    if row.link_ref:
        if _outcome(db, row, row.link_ref)[0] == "waiting":
            _withdraw(db, row, row.link_ref)
            return
        row.link_ref, row.link = "", "unsure"
    if row.operation == "make" and row.operation_ref:
        # a make still running would open what the suspend has closed
        outcome, why = _outcome(db, row, row.operation_ref)
        if outcome == "waiting":
            _withdraw(db, row, row.operation_ref)
            return
        if outcome == "done":
            row.box_made = True
        elif outcome in ("refused", "not_sent") and why != "not_made":
            row.operation = ""
        row.operation_ref = ""
    if row.operation == "suspend" and row.operation_ref:
        outcome, why = _outcome(db, row, row.operation_ref)
        if outcome == "waiting":
            return
        if outcome == "done":
            _set(row, "closed")
            row.operation_ref = ""
            mailbox.note(db, row, "people.work_mailbox.closed")
        elif why == "not_ours":
            _set(row, "not_closed", why)
            row.operation_ref, row.told_at = "", None
            mailbox.note(db, row, "people.work_mailbox.not_closed")
        else:
            _later(row, why or outcome, now)
        return
    if not row.box_made and row.operation == "":
        _set(row, "closed")  # nothing was ever asked of the server
        return
    if _waits(row, now):
        return
    found = _connection(db, row.tenant_id)
    if found is None:
        row.said = "no_connection"
        return
    row.operation_ref = _send(db, row, found[0], "suspend")
    row.operation, row.said = "suspend", ""


def _holders(db: Session, tenant_id: UUID, right: str) -> list[UUID]:
    held = current_staff(db, tenant_id, code=right).subquery()
    return sorted(db.scalars(select(held.c[0])))


def _tell(db: Session, row: WorkMailbox, employee: Employee, now: datetime) -> None:
    """Once: the one decision, and a box that stays open."""
    if row.told_at is not None:
        return
    if row.state == "choose":
        notice, right = mailbox.CHOOSE_NOTICE, "people.employee.change"
    elif row.state == "not_closed":
        notice, right = mailbox.STILL_OPEN_NOTICE, "integration.connections.manage"
    elif row.state == "closing":
        since = row.since if row.since.tzinfo else row.since.replace(tzinfo=UTC)
        hours = int(resolve(db, TELL_AFTER, tenant_id=row.tenant_id))
        if since > now - timedelta(hours=hours):
            return
        notice, right = mailbox.STILL_OPEN_NOTICE, "integration.connections.manage"
    else:
        return
    raise_notice(
        db,
        row.tenant_id,
        notice.code,
        key=f"{notice.code}:{row.id}:{row.since.isoformat()}",
        values={"name": employee.employee_name or ""},
        audiences={
            notice.audiences[0]: [
                one
                for one in _holders(db, row.tenant_id, right)
                if one != employee.party_id
            ]
        },
        now=now,
    )
    row.told_at = now


def advance(db: Session, row: WorkMailbox, now: datetime) -> None:
    employee = db.get(Employee, row.employee_id)
    if employee is None:
        return
    # caught up where the event was missed; on the last day itself the event says
    if employee.status in work.ENDED and not work.works_here(
        employee, work.day_of(db, row.tenant_id)
    ):
        _ask_to_close(db, row)
    if row.state == "asked":
        _make(db, row, employee, now)
    elif row.state == "made":
        _password(db, row, employee, now)
    elif row.state == "closing":
        _close(db, row, now)
    _tell(db, row, employee, now)
    db.flush()


def follow(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Each mailbox in a save of its own: a fault on one stops nobody else's."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        waiting = db.scalars(
            select(WorkMailbox.id)
            .where(
                WorkMailbox.tenant_id == tenant_id,
                WorkMailbox.state != "closed",
            )
            .order_by(WorkMailbox.since)
        ).all()
    done = failed = 0
    for row_id in waiting:
        try:
            with sessions.transaction() as db:
                row = db.scalar(
                    select(WorkMailbox)
                    .where(WorkMailbox.tenant_id == tenant_id, WorkMailbox.id == row_id)
                    .with_for_update(skip_locked=True)
                )
                if row is None:
                    continue
                advance(db, row, datetime.now(UTC))
                done += 1
        except Exception:
            _LOG.exception("mailbox %s not moved", row_id)
            failed += 1
    return JobOutcome(counters={"looked_at": done, "failed": failed})


# ── the first password, by link ────────────────────────────────────────────


def _may_set(db: Session, tenant_id: UUID, employee_id: UUID) -> WorkMailbox | None:
    """Asked again each time: still employed, the box made, no password yet."""
    row = mailbox.row_of(db, tenant_id, employee_id)
    employee = db.get(Employee, employee_id)
    if row is None or employee is None or employee.status in work.ENDED:
        return None
    return row if row.state == "made" and row.link == "link_sent" else None


def _held(db: Session, tenant_id: UUID, employee_id: UUID) -> HeldAddress | None:
    row = mailbox.row_of(db, tenant_id, employee_id)
    employee = db.get(Employee, employee_id)
    found = _connection(db, tenant_id)
    if row is None or employee is None or employee.status in work.ENDED or not found:
        return None
    emails = _emails(db, tenant_id, employee.party_id)
    # somebody known here already may have no contact but the one they sign in with
    person = db.get(Party, employee.party_id)
    signs = str(person.email or "").lower() if person is not None else ""
    if signs and signs not in {address for address, _ in emails}:
        emails.append((signs, ""))
    address = private_of(
        row.private_address,
        emails,
        found[1],
        row.address or "",
    )
    since = row.since if row.since.tzinfo else row.since.replace(tzinfo=UTC)
    return HeldAddress(address, since) if address else None


def _shown(db: Session, tenant_id: UUID, employee_id: UUID) -> dict | None:
    employee = db.get(Employee, employee_id)
    if employee is None or _may_set(db, tenant_id, employee_id) is None:
        return None
    return {"date_of_joining": employee.date_of_joining}


def set_password(
    db: Session, tenant_id: UUID, employee_id: UUID, given: Mapping[str, str]
) -> LinkDone:
    """The password goes into the integrator's sealed value and nowhere else."""
    mailbox.row_of(db, tenant_id, employee_id, lock=True)
    row = _may_set(db, tenant_id, employee_id)
    found = _connection(db, tenant_id)
    if row is None:
        raise LinkRefused(_GONE)
    if found is None:
        raise LinkRefused(_LATER)
    password = given.get("password", "")
    if password != given.get("again", ""):
        raise LinkRefused(_DIFFER)
    least = int(resolve(db, SHORTEST, tenant_id=tenant_id))
    if not least <= len(password) <= 128:
        raise LinkRefused(
            T("people_mailbox.short", f"A password needs {least} to 128 characters")
        )
    row.attempt += 1
    try:
        row.link_ref = _send(db, row, found[0], "first_password", password=password)
    except ValueError:
        raise LinkRefused(_LATER) from None
    row.link = "asked"
    end_links(
        db, tenant_id=tenant_id, purpose=mailbox.PURPOSE_CODE, record_id=employee_id
    )
    mailbox.note(db, row, "people.work_mailbox.password_asked")
    return LinkDone(_DONE)


_TITLE = T("people_mailbox.password", "Choose the password of your work mailbox")
_GONE = T("people_mailbox.gone", "This link no longer works")
_LATER = T("people_mailbox.later", "That did not work. Try again later.")
_DIFFER = T("people_mailbox.differ", "The two passwords are not the same")
_DONE = T(
    "people_mailbox.done",
    "Your password is being set. Try signing in to your mail in a few minutes.",
)

_PURPOSE = LinkPurpose(
    code=mailbox.PURPOSE_CODE,
    title=_TITLE,
    follows=MAKE,
    right="people.employee.change",
    kind="employee",
    fields=("date_of_joining",),
    show=_shown,
    address_of=_held,
    act=LinkAct(
        T("people_mailbox.set", "Set the password"),
        set_password,
        fields=(
            ("password", T("people_mailbox.new", "New password"), "password"),
            ("again", T("people_mailbox.again", "The same again"), "password"),
        ),
    ),
    hours=24,
    address_hours=0,
)

_PAGE = T("people_mailbox.settings", "Work mailboxes")
_MANAGE = "integration.connections.manage"

module = ModuleManifest(
    code="people_mailbox",
    version="0.1.0",
    joins=("people", "integration", "access_link", "party"),
    effects=("sends_outside", "gives_access"),
    switch=MAKE,
    job_package="dotmac_people",
    link_purposes=(_PURPOSE,),
    setting_domains=(str(_AREA),),
    words=(_PAGE,),
    settings_pages=(
        SettingsPageSpec(
            code="people_mailbox.settings",
            title=_PAGE,
            group="people",
            fields=(
                SettingsField(str(_AREA), MAKE.key, "switch", section="mail"),
                SettingsField(str(_AREA), PATTERN.key, "choice", section="mail"),
                SettingsField(str(_AREA), DAYS_BEFORE.key, "number", section="mail"),
                SettingsField(str(_AREA), SHORTEST.key, "number", section="mail"),
                SettingsField(str(_AREA), TELL_AFTER.key, "number", section="mail"),
                *(
                    SettingsField("auth", spec.key, "number", section="mail")
                    for spec in _PURPOSE.settings()
                ),
            ),
            sections=(SettingsSection("mail", _PAGE),),
            read=_MANAGE,
            manage=_MANAGE,
        ),
    ),
    event_handlers=(
        EventHandlerSpec(
            event_type=HIRED,
            name="people_mailbox.hired",
            handler="dotmac_people.mailbox_link:heard_hired",
            after_absence="nothing",
            held_because="no mailbox is made while the switch is off",
        ),
        EventHandlerSpec(
            event_type=LEFT,
            name="people_mailbox.left",
            handler="dotmac_people.mailbox_link:heard_left",
            after_absence="people_mailbox.follow",
            even_off=True,
        ),
    ),
    jobs=(
        JobSpec(
            code="people_mailbox.follow",
            handler="dotmac_people.mailbox_link:follow",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
            mode="own_session",
            even_off=True,
        ),
    ),
    contributions=(
        Contribution(HIRED_HERE, HiredHere("mailbox", hired_here)),
        # what is asked for and what decides it, both there or neither: an
        # application without this link neither asks for a mailbox nor needs a gate
        Contribution(
            "integration.capability_contracts", Partner("people", (CONTRACTS, {}))
        ),
        Contribution(
            equipment.GATE_POINT,
            equipment.SendGate("people_mailbox", (CAPABILITY,), may_send),
        ),
    ),
)

__all__ = [
    "advance",
    "follow",
    "heard_hired",
    "heard_left",
    "hired_here",
    "may_send",
    "module",
    "private_of",
    "set_password",
    "slug",
]
