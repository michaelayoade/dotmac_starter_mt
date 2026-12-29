"""Every notice and what became of it, for staff: one declared list, drawn by
the shared pages. Staff never see a message's text."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.datasets import STAFF, Viewer
from dotmac_kernel.delivery_models import (
    DELIVERY_BOUNCED,
    DELIVERY_FAILED,
    DELIVERY_REJECTED,
    DISPATCH_DEAD,
    DISPATCH_FAILED,
    DISPATCH_PENDING,
    DISPATCH_SENT,
    DISPATCH_SUPPRESSED,
    CommunicationDelivery,
    CommunicationDispatch,
)
from dotmac_kernel.delivery_requeue import outcome_is_unknown
from dotmac_kernel.lists import (
    ActionField,
    ActionKind,
    ActionRefused,
    ActionSpec,
    FilterSpec,
    ListContext,
    ListSpec,
    TabSpec,
    VersionSpec,
)
from dotmac_kernel.models import Party
from dotmac_kernel.private_records import named_in, names, private_kinds, private_rights
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from sqlalchemy import and_, exists, func, or_, select, true
from sqlalchemy.orm import aliased

from dotmac_template_studio import notice_service, template_list
from dotmac_template_studio.models import NoticeMessage
from dotmac_template_studio.notices import SCREEN, installed_notices
from dotmac_template_studio.sending import STALE, SUSPENDED, WITHDRAWN

ALL: Final = "template_studio.messages"
MANAGE: Final = "template_studio.notices.manage"


def _uuid(raw: object) -> UUID | None:
    try:
        return UUID(str(raw))
    except ValueError:
        return None


def _label(code: str) -> str:
    notice = installed_notices().get(code)
    return notice.label if notice else code


def _known(ctx: ListContext) -> Any:
    """Not a message about a private record this person may not know. The key
    a notice is raised under holds the record's id; where none can be read from
    it, nobody is shown the message."""
    viewer = Viewer(UUID(ctx.actor_id), ctx.can, STAFF, db=ctx.db)
    where = []
    for kind, table in private_kinds():
        said = names(kind, table)
        about = [
            code
            for code, notice in installed_notices().items()
            if notice.about in said or code.startswith(tuple(said))
        ]
        if about:
            where.append(
                or_(
                    NoticeMessage.notice_code.not_in(about),
                    named_in(
                        NoticeMessage.dedupe_key, kind.code, ctx.tenant_id, viewer
                    ),
                )
            )
    return and_(true(), *where)


def _saying() -> list[str]:
    """The notices whose recipient a list says. One that isn't installed (its
    module is off) is not among them: it may be one that hides."""
    return sorted(c for c, n in installed_notices().items() if not n.hides_recipient)


class _Reader:
    """One page of notice rows, read from the database."""

    def statement(self, ctx: ListContext, query: Any) -> Any:
        raise NotImplementedError

    def order(self, query: Any) -> Any:
        column = (
            NoticeMessage.stops_on
            if query.sort_by == "stops_on"
            else NoticeMessage.created_at
        )
        return column.asc() if query.sort_dir == "asc" else column.desc()

    def shown(self, ctx: ListContext, found: Sequence[Any]) -> list[dict[str, Any]]:
        raise NotImplementedError

    def _window(
        self, ctx: ListContext, query: Any, offset: int, limit: int
    ) -> list[dict[str, Any]]:
        statement = self.statement(ctx, query)
        found = ctx.db.execute(
            statement.order_by(self.order(query), NoticeMessage.id)
            .offset(offset)
            .limit(limit)
        ).all()
        return self.shown(ctx, found)

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return self._window(ctx, query, query.offset, query.per_page)

    def count(self, ctx: ListContext, query: Any) -> int:
        held = self.statement(ctx, query).subquery()
        return ctx.db.scalar(select(func.count()).select_from(held)) or 0

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[dict[str, Any]]:
        return self._window(ctx, query, 0, limit)

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return [row["id"] for row in self.rows(ctx, query, limit=limit)]


# ── Every notice, for staff ─────────────────────────────────────────────────

_PROBLEMS = (
    notice_service.NO_ADDRESS,
    notice_service.NO_RECIPIENT,
    notice_service.FAILED,
    STALE,
    SUSPENDED,
    WITHDRAWN,
)


def _not_warned() -> Any:
    """A warning of a stop that has not reached the customer on any channel. A
    screen message does not count, and neither does a copy to staff."""
    other = aliased(NoticeMessage)
    reached = exists().where(
        other.tenant_id == NoticeMessage.tenant_id,
        other.notice_code == NoticeMessage.notice_code,
        other.dedupe_key == NoticeMessage.dedupe_key,
        other.for_customer.is_(True),
        other.channel != SCREEN,
        exists().where(
            CommunicationDispatch.tenant_id == other.tenant_id,
            CommunicationDispatch.dispatch_id == other.dispatch_id,
            CommunicationDispatch.status == DISPATCH_SENT,
        ),
        ~exists().where(
            CommunicationDelivery.tenant_id == other.tenant_id,
            CommunicationDelivery.dispatch_id == other.dispatch_id,
            CommunicationDelivery.status.in_((DELIVERY_REJECTED, DELIVERY_BOUNCED)),
        ),
    )
    return and_(
        NoticeMessage.stops_on.is_not(None),
        NoticeMessage.for_customer.is_(True),
        ~reached.correlate(NoticeMessage),
    )


def _refused() -> Any:
    """A bounce or refusal that arrived, also after the message was handed on."""
    return exists().where(
        CommunicationDelivery.tenant_id == NoticeMessage.tenant_id,
        CommunicationDelivery.dispatch_id == NoticeMessage.dispatch_id,
        CommunicationDelivery.status.in_((DELIVERY_REJECTED, DELIVERY_BOUNCED)),
    )


def _not_reached() -> Any:
    return or_(
        NoticeMessage.status.in_(_PROBLEMS),
        CommunicationDispatch.status.in_(
            (DISPATCH_FAILED, DISPATCH_DEAD, DISPATCH_SUPPRESSED)
        ),
        _refused(),
    )


def _waiting() -> Any:
    return and_(
        NoticeMessage.status == notice_service.QUEUED,
        CommunicationDispatch.status == DISPATCH_PENDING,
    )


#: The receipt's code of a message a person closed unsent (the integrator's).
_NOT_SENT: Final = "not_sent"

_STATES: Final = {
    "waiting": ("Waiting", "info"),
    "sent": ("Sent", "positive"),
    "failed": ("Failed", "negative"),
    "not_sent": ("Not sent", "neutral"),
    "unknown": ("Unknown", "warning"),
    "given_up": ("Not sent, given up", "negative"),
    "stale": ("Too old, not sent", "warning"),
    "withdrawn": ("Withdrawn", "neutral"),
    "suspended": ("Not sent: suspended", "neutral"),
    "suppressed": ("Blocked address", "warning"),
    "no_address": ("Not reachable", "warning"),
    "no_recipient": ("Reached nobody", "negative"),
    "opted_out": ("Switched off by the person", "neutral"),
    "same_address": ("Same address, told once", "neutral"),
}


class AllReader(_Reader):
    @property
    def permissions(self) -> frozenset[str]:
        """What `_known` asks of each private kind, so the page looks it up."""
        return private_rights()

    def statement(self, ctx: ListContext, query: Any) -> Any:
        statement = (
            select(NoticeMessage, CommunicationDispatch.status, Party.display_name)
            .outerjoin(
                CommunicationDispatch,
                and_(
                    CommunicationDispatch.tenant_id == NoticeMessage.tenant_id,
                    CommunicationDispatch.dispatch_id == NoticeMessage.dispatch_id,
                ),
            )
            .outerjoin(Party, Party.id == NoticeMessage.party_id)
            .where(NoticeMessage.tenant_id == ctx.tenant_id, _known(ctx))
        )
        view = query.filter_value("state")
        if view == "not_reached":
            statement = statement.where(_not_reached())
        elif view == "before_stop":
            statement = statement.where(_not_warned())
        elif view == "waiting":
            statement = statement.where(_waiting())
        needle = (query.search or "").strip()
        if needle:
            statement = statement.where(
                or_(
                    NoticeMessage.notice_code.icontains(needle, autoescape=True),
                    and_(
                        Party.display_name.icontains(needle, autoescape=True),
                        NoticeMessage.notice_code.in_(_saying()),
                    ),
                )
            )
        return statement

    def _state(self, ctx: ListContext, row: Any, dispatch: str | None) -> str:
        if row.status in (STALE, SUSPENDED, WITHDRAWN) or dispatch is None:
            return "sent" if row.status == notice_service.SENT else row.status
        if dispatch == DISPATCH_PENDING:
            return "waiting"
        if dispatch == DISPATCH_DEAD:
            unknown = outcome_is_unknown(ctx.db, ctx.tenant_id, row.dispatch_id)
            return "unknown" if unknown else "given_up"
        if dispatch == DISPATCH_SENT:
            return "sent"
        return dispatch

    def _receipt_refused(self, ctx: ListContext, ids: list[UUID]) -> set[UUID]:
        return set(
            ctx.db.scalars(
                select(CommunicationDelivery.dispatch_id).where(
                    CommunicationDelivery.tenant_id == ctx.tenant_id,
                    CommunicationDelivery.dispatch_id.in_(ids),
                    CommunicationDelivery.status.in_(
                        (DELIVERY_REJECTED, DELIVERY_BOUNCED)
                    ),
                )
            )
        )

    def _closed_unsent(self, ctx: ListContext, ids: list[UUID]) -> set[UUID]:
        """Those a person closed as not sent: nothing is broken."""
        return set(
            ctx.db.scalars(
                select(CommunicationDelivery.dispatch_id).where(
                    CommunicationDelivery.tenant_id == ctx.tenant_id,
                    CommunicationDelivery.dispatch_id.in_(ids),
                    CommunicationDelivery.response_code == _NOT_SENT,
                )
            )
        )

    def _given_up(self, ctx: ListContext, ids: list[UUID]) -> dict[UUID, str]:
        """Why, for those a sender gave up on: the failed receipt's code."""
        return {
            found: code
            for found, code in ctx.db.execute(
                select(
                    CommunicationDelivery.dispatch_id,
                    CommunicationDelivery.response_code,
                ).where(
                    CommunicationDelivery.tenant_id == ctx.tenant_id,
                    CommunicationDelivery.dispatch_id.in_(ids),
                    CommunicationDelivery.status == DELIVERY_FAILED,
                )
            )
            if code
        }

    def shown(self, ctx: ListContext, found: Sequence[Any]) -> list[dict[str, Any]]:
        sent_ids = [r.dispatch_id for r, _, _ in found if r.dispatch_id]
        why = self._given_up(ctx, sent_ids)
        refused = self._receipt_refused(ctx, sent_ids)
        closed = self._closed_unsent(ctx, sent_ids)
        out = []
        said = set(_saying())
        for row, dispatch, name in found:
            state = self._state(ctx, row, dispatch)
            if row.dispatch_id in closed:
                state = "not_sent"
            elif row.dispatch_id in refused:
                state = "failed"
            label, tone = _STATES.get(state, (state, "neutral"))
            out.append(
                {
                    "id": str(row.id),
                    "kind": _label(row.notice_code),
                    "person": name or "" if row.notice_code in said else "Hidden",
                    "channel": row.channel,
                    "state": {"label": label, "tone": tone},
                    "reason": row.reason
                    or (why.get(row.dispatch_id, "") if state == "given_up" else ""),
                    "raised_at": row.created_at.replace(tzinfo=UTC)
                    if row.created_at.tzinfo is None
                    else row.created_at,
                    "sent_again": row.sent_again,
                    "stops_on": row.stops_on,
                    # what the version covers; never drawn
                    "state_code": state,
                }
            )
        return out

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        wanted = {found for found in map(_uuid, ids) if found is not None}
        query = _Everything()
        found = ctx.db.execute(
            self.statement(ctx, query).where(NoticeMessage.id.in_(wanted))
        ).all()
        return {row["id"]: row for row in self.shown(ctx, found)}


class _Everything:
    """No filter and no search."""

    search = ""

    def filter_value(self, key: str) -> str:
        return ""


def _version(state: str, sent_again: int) -> str:
    return f"{state}|{sent_again}"


def _read_any(ctx: ListContext, record_id: str) -> str | None:
    wanted = _uuid(record_id)
    held = ctx.db.scalar(
        select(NoticeMessage.id)
        .where(NoticeMessage.tenant_id == ctx.tenant_id, NoticeMessage.id == wanted)
        .with_for_update()
    )
    if held is None:
        return None
    row = AllReader().records(ctx, [record_id]).get(str(held))
    if row is None:
        return None
    return _version(row["state_code"], row["sent_again"])


_REFUSED = T("template_studio.refused.send_again", "This cannot be sent again")
_TWICE = T(
    "template_studio.refused.may_arrive_twice",
    "It may already have arrived. Say that a second copy is accepted",
)


def _send_again(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    wanted = _uuid(record_id)
    if wanted is None or not AllReader().records(ctx, [record_id]):
        raise ActionRefused(_REFUSED)
    accept = bool(values.get("accept_duplicate"))
    if str(expected).startswith("unknown|") and not accept:
        raise ActionRefused(_TWICE)
    try:
        notice_service.send_again(
            ctx.db,
            ctx.tenant_id,
            wanted,
            actor_party_id=UUID(ctx.actor_id),
            accept_duplicate=accept,
            now=ctx.now,
        )
    except notice_service.CannotSendAgain as error:
        raise ActionRefused(_REFUSED) from error


def column(key: str, label: str, kind: str = "text", **how: Any) -> ColumnSpec:
    name = T(f"template_studio.col.{key}", label)
    return ColumnSpec(key, name, True, kind=kind, **how)


ALL_CATALOGUE = ColumnCatalogueSpec(
    ALL,
    (
        column("kind", "Kind", priority=1),
        column("person", "To", priority=1),
        column("channel", "Channel"),
        column("state", "Status", "status", priority=1),
        column("reason", "Reason"),
        column("raised_at", "Raised", "date", sortable=True),
        column("stops_on", "Service stops", "date", sortable=True),
        column("sent_again", "Sent again", "number", priority=3),
    ),
    default_sort="raised_at",
    default_direction="desc",
    page_size=25,
    page_sizes=(10, 25, 50, 100),
)

ALL_LIST = ListSpec(
    code=ALL,
    title=T("template_studio.list.messages", "Messages"),
    route="messages",
    read=MANAGE,
    columns=ALL,
    reader=AllReader(),
    version=VersionSpec(
        of=lambda row: _version(row["state_code"], row["sent_again"]),
        read=_read_any,
    ),
    filters=(
        FilterSpec(
            "state",
            T("template_studio.filter.state", "Status"),
            options=(
                ("not_reached", T("template_studio.view.not_reached", "Not reached")),
                ("waiting", T("template_studio.view.waiting", "Waiting")),
                (
                    "before_stop",
                    T("template_studio.view.before_stop", "Not warned of a stop"),
                ),
            ),
        ),
    ),
    tabs=(
        TabSpec("all", T("template_studio.tab.all", "All")),
        TabSpec(
            "not_reached",
            T("template_studio.tab.not_reached", "Not reached"),
            {"state": "not_reached"},
        ),
        TabSpec(
            "before_stop",
            T("template_studio.tab.before_stop", "Not warned of a stop"),
            {"state": "before_stop"},
        ),
        TabSpec(
            "waiting",
            T("template_studio.tab.waiting", "Waiting"),
            {"state": "waiting"},
        ),
    ),
    actions=(
        ActionSpec(
            "send_again",
            T("template_studio.action.send_again", "Send again"),
            MANAGE,
            _send_again,
            confirm=T(
                "template_studio.action.send_again.effect",
                "The message is sent once more.",
            ),
            fields=(
                ActionField(
                    "accept_duplicate",
                    T(
                        "template_studio.field.accept_duplicate",
                        "It may arrive twice",
                    ),
                    "checkbox",
                ),
            ),
            applies_to=lambda row: row["state_code"] in ("failed", "unknown"),
            unavailable=_REFUSED,
            refusals=(_REFUSED, _TWICE),
            how=ActionKind.CHANGE,
        ),
    ),
)

LISTS: Final = (ALL_LIST, template_list.LIST)
CATALOGUES: Final = (ALL_CATALOGUE, template_list.CATALOGUE)

__all__ = ["CATALOGUES", "LISTS"]
