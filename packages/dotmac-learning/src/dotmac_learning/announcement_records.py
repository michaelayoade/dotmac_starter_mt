"""An announcement as a declared kind: posted to a class, to departments or to
everybody, and its readers are told. Posting runs the module's command.

Removing one is not here: a delete goes to the recycle bin, and this table has
no columns for it yet. Whoever posted it takes it down, and it is read no more."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from html import escape
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    existing,
    kept,
    link,
    moment,
    none,
    text,
)
from dotmac_kernel.doctype import kind as declare_kind
from dotmac_kernel.doctype_resource import Resource, resource
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.models import Party, PartyType
from dotmac_kernel.notice_road import (
    NoticeDeclaration,
    raise_notice,
    withdraw_notices,
)
from dotmac_kernel.record_kind import action
from dotmac_kernel.role_rights import is_super_administrator
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import or_, select

from dotmac_learning import announcements, departments
from dotmac_learning import records as _classes  # noqa: F401  (declares the class)
from dotmac_learning.announcement_contracts import (
    CreateAnnouncementCommand,
    DeleteAnnouncementCommand,
)
from dotmac_learning.attempt_contracts import AttemptAuditContext
from dotmac_learning.delivery_models import Announcement, AnnouncementDepartment

_SHOWN: Final = Use.LIST | Use.PAGE

NOTICE: Final = NoticeDeclaration(
    code="learning.announcement",
    label="Announcement",
    variables=("title", "message"),
    audiences=("person",),
    outside=(),
    channels=("screen", "email"),
    sample={"title": "Made up", "message": "Made up"},
)
TEXTS: Final = (
    *(
        MessageText(NOTICE.code, "{title}", "{message}", channel)
        for channel in NOTICE.channels
    ),
    # a phone shows little: the title alone. Sent only where a company turns
    # push on for this notice and has a connection for it
    MessageText(NOTICE.code, "{title}", "{title}", "push"),
)

existing(
    Announcement,
    declare_kind(
        "learning_announcement",
        "Announcement",
        read="learning.announcement.read",
        change="learning.announcement.change",
        lifecycle=none("posted once"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="title",
        ends=kept("What learners were told."),
        never_from_file="Learners are told as soon as it is written.",
    ),
    forms=True,
    cohort_id=link("learning_class", "Class", uses=_SHOWN | Use.FILTER | Use.CREATE),
    title=text("Title", 200, uses=_SHOWN | Use.SEARCH | Use.CREATE),
    body_md=text("Message", uses=Use.PAGE | Use.CREATE),
    withdrawn_at=moment("Withdrawn", uses=_SHOWN),
)


# Written only with its announcement, and read by whoever may change
# announcements (who sees them all): the titles of a department stay its own.
existing(
    AnnouncementDepartment,
    declare_kind(
        "learning_announcement_department",
        "Department an announcement is for",
        read="learning.announcement.change",
        change="learning.announcement.change",
        lifecycle=none("said when it is posted"),
        sees=THROUGH_PARENT,
        parent="announcement_id",
        title="id",
        ends=kept("Who an announcement was for."),
        no_import="said when the announcement is posted",
        made_by=(
            "learning.announcement.create",
            "learning.announcement.add_department",
        ),
    ),
    announcement_id=link("learning_announcement", "Announcement", uses=Use.LIST),
)


def _authors(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    return dict(
        db.execute(
            select(Announcement.id, Party.display_name)
            .join(Party, Party.id == Announcement.author_person_id)
            .where(Announcement.id.in_(ids))
        ).all()
    )


def _as_html(written: str) -> str:
    """What was typed, as text: paragraphs at empty lines, nothing read as markup."""
    parts = (part.strip() for part in written.replace("\r\n", "\n").split("\n\n"))
    return "".join(f"<p>{escape(p).replace(chr(10), '<br>')}</p>" for p in parts if p)


def _told(db: Any, fact: Any, recipients: tuple[UUID, ...]) -> None:
    """One occurrence for the post: the road tells each person once, also who
    is in a class and a department of it, or in a department added later."""
    raise_notice(
        db,
        fact.tenant_id,
        NOTICE.code,
        key=f"{NOTICE.code}:{fact.id}",
        values={"title": fact.title, "message": fact.body_md},
        audiences={"person": list(recipients)},
        now=datetime.now(UTC),
    )


def _departments(ctx: ListContext) -> list[tuple[str, str]]:
    return [(str(i), name) for i, name in departments.choices(ctx.db, ctx.tenant_id)]


def _chosen_department(ctx: ListContext, given: Any) -> UUID:
    for value, _ in _departments(ctx):
        if value == str(given):
            return UUID(value)
    raise ConflictError("There is no such department.", code="blocked")


def _for_departments(
    db: Any, scope: Any, ids: Sequence[Any], viewer: Any
) -> dict[Any, str]:
    names = dict(departments.choices(db, scope.tenant_id))
    said: dict[Any, list[str]] = {}
    for announcement, department in db.execute(
        select(
            AnnouncementDepartment.announcement_id,
            AnnouncementDepartment.department_id,
        ).where(
            AnnouncementDepartment.tenant_id == scope.tenant_id,
            AnnouncementDepartment.announcement_id.in_(ids),
        )
    ):
        if department in names:
            said.setdefault(announcement, []).append(names[department])
    return {one: ", ".join(sorted(found)) for one, found in said.items()}


def _add_department(
    ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]
) -> None:
    announcements.add_department(
        ctx.db,
        tenant_id=ctx.tenant_id,
        announcement_id=UUID(str(record_id)),
        department_id=_chosen_department(ctx, values["department"]),
        fanout=_told,
    )


def _take_down(
    ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]
) -> None:
    row = ctx.db.get(Announcement, UUID(str(record_id)), with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ConflictError("There is no such announcement.", code="blocked")
    if str(row.author_person_id) != str(ctx.actor_id) and not is_super_administrator(
        ctx.db, ctx.tenant_id, UUID(str(ctx.actor_id))
    ):
        raise ConflictError(
            "Only who posted it, or a super administrator, takes it down.",
            code="blocked",
        )
    if row.withdrawn_at is not None:
        raise ConflictError("It was taken down already.", code="blocked")
    announcements.delete(
        ctx.db,
        DeleteAnnouncementCommand(tenant_id=ctx.tenant_id, announcement_id=row.id),
    )
    found = withdraw_notices(
        ctx.db,
        ctx.tenant_id,
        (NOTICE.code,),
        f"{NOTICE.code}:{row.id}",
        reason="taken down",
    )
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=str(ctx.actor_id),
        actor_party_id=UUID(str(ctx.actor_id)),
        source_application="learning",
        action="announcement.taken_down",
        entity_type="announcement",
        entity_id=str(row.id),
        details={
            "messages_withdrawn": found.stopped,
            "messages_already_sent": len(found.gone),
        },
    )


def _post(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    author = ctx.db.get(Party, UUID(str(ctx.actor_id)))
    if author is None or author.party_type != PartyType.person:
        raise ConflictError("Only a person posts an announcement.", code="blocked")
    title = str(values["title"]).strip()
    written = str(values["body_md"]).strip()
    if not title or not written:
        raise ConflictError("Write a title and a message.", code="blocked")
    chosen = values.get("cohort_id")
    wanted = values.get("department")
    command = CreateAnnouncementCommand(
        tenant_id=ctx.tenant_id,
        author_person_id=author.id,
        title=title,
        body_md=written,
        body_html=_as_html(written),
        cohort_id=UUID(str(chosen)) if chosen else None,
        department_ids=(_chosen_department(ctx, wanted),) if wanted else (),
    )
    said = AttemptAuditContext(
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=str(ctx.actor_id),
        source_application="learning",
    )
    return announcements.create(ctx.db, command, audit_context=said, fanout=_told).id


def _own(viewer: Any) -> Any:
    """Without the change right: what is for them, and what they posted."""
    return or_(
        announcements.seen_by(viewer.person_id),
        Announcement.author_person_id == viewer.person_id,
    )


RESOURCES: Final[tuple[Resource, ...]] = (
    resource(
        Announcement,
        create=_post,
        changes=False,
        sees_all="learning.announcement.change",
        own=_own,
        ask=(
            ActionField(
                "department",
                T("learning.field.department", "For department"),
                "select",
                options=_departments,
            ),
        ),
        actions=(
            action(
                "add_department",
                T("learning.action.add_department", "Send to a department"),
                "learning.announcement.change",
                _add_department,
                ask=(
                    ActionField(
                        "department",
                        T("learning.field.department", "For department"),
                        "select",
                        required=True,
                        options=_departments,
                    ),
                ),
                when=lambda ctx: bool(_departments(ctx)),
            ),
            action(
                "take_down",
                T("learning.action.take_down", "Take down"),
                "learning.announcement.change",
                _take_down,
                confirm=T(
                    "learning.confirm.take_down",
                    "It is no longer listed. Messages not yet sent or not yet "
                    "read are taken back; what was sent or read stays.",
                ),
            ),
        ),
        computed=(
            computed("author_name", "Posted by", _authors),
            computed("departments", "Departments", _for_departments),
        ),
    ),
)

__all__ = ["NOTICE", "RESOURCES", "TEXTS"]
