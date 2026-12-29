"""A work mailbox as People keeps it, and the three things a person decides
about one. Nothing here talks to a mail server: the link composed beside the
integrator does (``mailbox_link``)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.access_links import end_links
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.notice_road import NoticeDeclaration
from dotmac_kernel.record_kind import action
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_people import work
from dotmac_people.contracts import EmployeeStatus
from dotmac_people.models import Employee, WorkMailbox

#: The purpose of the link that sets a first password.
PURPOSE_CODE: Final = "people_mailbox.password"
#: Once one of these, no link is made again from here.
GIVEN: Final = ("asked", "set", "unsure")
#: Whoever reads these can get a certificate for the company's domain.
RESERVED: Final = frozenset(
    {
        "postmaster",
        "hostmaster",
        "webmaster",
        "admin",
        "administrator",
        "abuse",
        "security",
        "root",
    }
)
_ADDRESS: Final = re.compile(r"[a-z0-9][a-z0-9._+-]{0,63}@[a-z0-9.-]{1,188}")


def _declared(code: str, label: str, audience: str) -> NoticeDeclaration:
    return NoticeDeclaration(
        code=f"people_mailbox.{code}",
        label=label,
        variables=("name",),
        audiences=(audience,),
        channels=("email", "screen"),
        outside=(),
        sample={"name": "Ada Obi"},
    )


CHOOSE_NOTICE: Final = _declared("choose", "Choose another mailbox address", "staff_hr")
STILL_OPEN_NOTICE: Final = _declared(
    "still_open", "A leaver's work mailbox is not closed", "administrators"
)


#: Without a shipped text a message is never sent.
TEXTS: Final = tuple(
    MessageText(notice.code, subject, body, channel)
    for notice, subject, body in (
        (
            CHOOSE_NOTICE,
            "Another mailbox address: {name}",
            "The work mailbox of {name} can't have the address that was asked. "
            "Choose another one on their staff record.",
        ),
        (
            STILL_OPEN_NOTICE,
            "Work mailbox still open: {name}",
            "{name} has left and their work mailbox is not closed yet. Close it "
            "on the mail server; their staff record says why.",
        ),
    )
    for channel in notice.channels
)


def row_of(
    db: Session, tenant_id: UUID, employee_id: UUID, *, lock: bool = False
) -> WorkMailbox | None:
    wanted = select(WorkMailbox).where(
        WorkMailbox.tenant_id == tenant_id, WorkMailbox.employee_id == employee_id
    )
    return db.scalar(wanted.with_for_update() if lock else wanted)


def taken_here(db: Session, tenant_id: UUID, address: str, employee_id: UUID) -> bool:
    """Another mailbox record holds it, an earlier person's too."""
    return (
        db.scalar(
            select(WorkMailbox.id)
            .where(
                WorkMailbox.tenant_id == tenant_id,
                WorkMailbox.address == address,
                WorkMailbox.employee_id != employee_id,
            )
            .limit(1)
        )
        is not None
    )


def note(
    db: Session, row: WorkMailbox, action: str, actor: UUID | None = None, **more: str
) -> None:
    """The history line. Never a password, never a server's text."""
    write_audit_event(
        db,
        tenant_id=row.tenant_id,
        actor_type="user" if actor else "system",
        actor_id=str(actor) if actor else None,
        action=action,
        entity_type="people.employee",
        entity_id=str(row.employee_id),
        details=dict(more),
    )


def _theirs(ctx: ListContext, record_id: UUID | str) -> tuple[Employee, WorkMailbox]:
    employee = ctx.db.get(Employee, UUID(str(record_id)), with_for_update=True)
    if (
        employee is None
        or employee.tenant_id != ctx.tenant_id
        or employee.status in work.ENDED
    ):
        raise ConflictError("They are not on the staff.", code="blocked")
    row = row_of(ctx.db, ctx.tenant_id, employee.id, lock=True)
    if row is None:
        raise ConflictError("No work mailbox was asked for them.", code="blocked")
    return employee, row


def _again(row: WorkMailbox, actor: UUID) -> None:
    row.state, row.said, row.operation, row.operation_ref = "asked", "", "", ""
    row.attempt += 1
    row.asked_by, row.since = actor, datetime.now(UTC)
    row.try_after = row.told_at = None


def choose_address(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    _, row = _theirs(ctx, record_id)
    address = str(values.get("mailbox_address") or "").strip().lower()
    if row.state != "choose":
        raise ConflictError("No other address is asked for.", code="blocked")
    if _ADDRESS.fullmatch(address) is None:
        raise ConflictError("That is not an e-mail address.", code="blocked")
    if address.partition("@")[0] in RESERVED or taken_here(
        ctx.db, ctx.tenant_id, address, row.employee_id
    ):
        raise ConflictError("This address is already in use.", code="blocked")
    actor = UUID(ctx.actor_id)
    row.address = address
    _again(row, actor)
    ctx.db.flush()
    note(ctx.db, row, "people.work_mailbox.address_chosen", actor, address=address)


def send_link(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    """Only until a password was set from here: after that whoever may change a
    private address could take over a mailbox in use."""
    _, row = _theirs(ctx, record_id)
    if row.state != "made":
        raise ConflictError("Their mailbox is not made and open.", code="blocked")
    if row.link in GIVEN:
        raise ConflictError(
            "A password was set from here once. A forgotten one is reset on the "
            "mail server.",
            code="blocked",
        )
    actor = UUID(ctx.actor_id)
    end_links(
        ctx.db, tenant_id=ctx.tenant_id, purpose=PURPOSE_CODE, record_id=row.employee_id
    )
    row.link, row.said, row.asked_by = "", "", actor
    row.private_address = None  # this press: the one on record now
    ctx.db.flush()
    note(
        ctx.db,
        row,
        "people.work_mailbox.link_again",
        actor,
        to="the private address on record now",
    )


def open_again(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    """Somebody taken on again: their own box, never by itself."""
    _, row = _theirs(ctx, record_id)
    if row.state != "closed" or not row.box_made:
        raise ConflictError("There is no closed mailbox of theirs.", code="blocked")
    actor = UUID(ctx.actor_id)
    _again(row, actor)
    ctx.db.flush()
    note(ctx.db, row, "people.work_mailbox.open_again", actor)


_SAID: Final = {
    "address_taken": "This address is already in use on the mail server. "
    "Choose another.",
    "reserved_name": "This address is kept for the mail server. Choose another.",
    "other_domain": "This address is of another domain. Choose another.",
    "bad_address": "This is no address the mail server takes. Choose another.",
    "no_name": "No address can be made from their name. Choose one.",
    "no_connection": "No mail server is connected.",
    "switched_off": "Making work mailboxes is switched off.",
    "no_private_address": "No one private e-mail of theirs is on record.",
    "no_web_address": "The web address for links is not set.",
    "no_person": "Press 'Send the mailbox password link again'.",
    "": "",
}
_LINK: Final = {
    "": "the password link is not sent yet",
    "link_sent": "the password link is sent",
    "asked": "the password is being set",
    "set": "the password is set",
    "unsure": "the password may be set: if signing in fails, reset it on the "
    "mail server",
    "refused": "the password was not taken: send the link again",
}
_BY_HAND: Final = (
    "This application does not close their work mailbox: do it on the mail server."
)


def line(row: WorkMailbox, *, suspended: bool = False) -> str:
    """What the staff record says. Never a server's own text."""
    why = _SAID.get(row.said, "The mail server did not do it; it is tried again.")
    address = row.address or "the address is not made yet"
    if row.state == "choose":
        return why or "Choose another address."
    if row.state == "made":
        words = f"Made: {row.address}, {_LINK.get(row.link, '')}."
        if suspended:
            words += " It stays open while they are suspended."
        if row.said == "no_connection":
            return f"{words} {_BY_HAND}"
        return f"{words} {why}".rstrip()
    if row.state == "closed":
        if not row.box_made:
            return "Not made: they left first."
        return (
            f"Suspended: {row.address}. Check forwarding and app passwords on the "
            "mail server."
        )
    if row.state == "not_closed" or (
        row.state == "closing" and row.said == "no_connection"
    ):
        return f"{address}: {_BY_HAND}"
    if row.state == "closing":
        return f"{address}: not closed yet, it is tried again."
    return f"Asked: {address}. {why}".rstrip()


def _section(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    row = row_of(ctx.db, ctx.tenant_id, UUID(record_id))
    if row is None or offset or not limit:
        return []
    employee = ctx.db.get(Employee, row.employee_id)
    suspended = employee is not None and employee.status == EmployeeStatus.SUSPENDED
    return [Entry(str(row.id), row.since, "", line(row, suspended=suspended))]


SECTION: Final = EntriesSection(
    "work_mailbox",
    T("people.section.work_mailbox", "Work mailbox"),
    _section,
    read="people.employee.read",
    needs_module="people_mailbox",
)


def _action(code: str, label: str, run: Any, **how: Any) -> Any:
    return action(
        code,
        T(f"people.action.{code}", label),
        "people.employee.change",
        run,
        needs_module="people_mailbox",
        **how,
    )


EMPLOYEE_ACTIONS: Final = (
    _action(
        "mailbox_address",
        "Choose another mailbox address",
        choose_address,
        ask=(
            ActionField(
                "mailbox_address",
                T("people.field.mailbox_address", "Mailbox address"),
                "email",
                required=True,
            ),
        ),
    ),
    _action(
        "mailbox_link",
        "Send the mailbox password link again",
        send_link,
        confirm=T(
            "people.confirm.mailbox_link",
            "A link to set the password goes to their private address.",
        ),
    ),
    _action(
        "mailbox_reopen",
        "Open the mailbox again",
        open_again,
        confirm=T(
            "people.confirm.mailbox_reopen",
            "Their suspended mailbox is opened again.",
        ),
    ),
)

__all__ = [
    "EMPLOYEE_ACTIONS",
    "GIVEN",
    "PURPOSE_CODE",
    "RESERVED",
    "SECTION",
    "line",
    "note",
    "row_of",
    "taken_here",
]
