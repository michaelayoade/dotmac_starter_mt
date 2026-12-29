"""The addresses nothing is sent to any more, not even about a person's own
service: after a bounce, or because somebody set it by hand. The one place such a
block is lifted, with a reason.

A complaint, an erasure and a person's own "stop these messages" are not shown
and are not lifted here. Lifting keeps the row: advertising stays off.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.consent import ConsentError, restore_transactional
from dotmac_kernel.consent_models import (
    REASON_BOUNCE,
    REASON_MANUAL,
    SCOPE_ALL,
    CommunicationSuppression,
)
from dotmac_kernel.contributions import ContributionError, NothingInstalled, partner
from dotmac_kernel.delivery import receipts_for_address
from dotmac_kernel.delivery_models import DELIVERY_BOUNCED, DELIVERY_COMPLAINT
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import (
    ActionKind,
    ActionRefused,
    ActionSpec,
    FilterSpec,
    ListContext,
    ListSpec,
    VersionSpec,
)
from dotmac_kernel.models import Party
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from sqlalchemy import and_, false, func, or_, select, true

CODE: Final = "template_studio.blocked_addresses"
READ: Final = "communications.suppression.read"
CHANGE: Final = "communications.suppression.change"
#: Who knows whose an address is, and what the viewer may see of it.
SCOPE_POINT: Final = "template_studio.blocked_scope"

#: The two reasons a person may lift. Every other one is the person's own.
_LIFTABLE: Final = (REASON_BOUNCE, REASON_MANUAL)
_WHY: Final = {
    REASON_BOUNCE: ("Bounced", "warning"),
    REASON_MANUAL: ("Set by hand", "neutral"),
}
_NOT_HERE: Final = T(
    "template_studio.refused.not_lifted_here",
    "This block isn't lifted here",
)


def _uuid(raw: object) -> UUID | None:
    try:
        return UUID(str(raw))
    except ValueError:
        return None


def _within(ctx: ListContext) -> Any:
    """The rows the viewer may see and lift (D-1796). Where nothing can say
    whose an address is, none."""
    giver = partner(SCOPE_POINT)
    if giver is None:
        return false()
    found = giver.within(
        ctx.db,
        ctx.tenant_id,
        ctx.can,
        CommunicationSuppression.party_id,
        CommunicationSuppression.address,
    )
    return true() if found is None else found


def _statement(ctx: ListContext) -> Any:
    tenant_id = ctx.tenant_id
    return (
        select(CommunicationSuppression, Party.display_name)
        .outerjoin(
            Party,
            and_(
                Party.tenant_id == CommunicationSuppression.tenant_id,
                Party.id == CommunicationSuppression.party_id,
            ),
        )
        .where(
            CommunicationSuppression.tenant_id == tenant_id,
            CommunicationSuppression.scope == SCOPE_ALL,
            CommunicationSuppression.reason.in_(_LIFTABLE),
            _within(ctx),
        )
    )


def _shown(row: CommunicationSuppression, name: str | None) -> dict[str, Any]:
    label, tone = _WHY[row.reason]
    since = row.created_at
    return {
        "id": str(row.id),
        "address": row.address,
        "person": name or "",
        "channel": row.channel,
        "why": {"label": label, "tone": tone},
        "details": row.note or "",
        "created_by": row.created_by,
        "since": since.replace(tzinfo=UTC) if since.tzinfo is None else since,
        # what the version covers; never drawn
        "reason_code": row.reason,
    }


def _set_by(ctx: ListContext, said: str | None) -> str:
    """Who set a block: a person by name, a provider by its report."""
    if not said:
        return "Not recorded"
    if said.startswith("delivery:"):
        return f"{said.removeprefix('delivery:')} report"
    if (who := _uuid(said)) is None:
        return said
    name = ctx.db.scalar(
        select(Party.display_name).where(
            Party.tenant_id == ctx.tenant_id, Party.id == who
        )
    )
    return name or said


def _named(ctx: ListContext, shown: dict[str, Any]) -> dict[str, Any]:
    return {**shown, "set_by": _set_by(ctx, shown["created_by"])}


def _held_said(ctx: ListContext, record_id: str | None) -> Sequence[tuple[Any, str]]:
    """What the confirmation shows of the block it lifts."""
    record = _Reader().records(ctx, [record_id or ""]).get(record_id or "")
    if record is None:
        return ()
    return (
        (T("template_studio.col.blocked_set_by", "Set by"), record["set_by"]),
        (
            T("template_studio.col.blocked_since", "Since"),
            f"{company_day(ctx.db, ctx.tenant_id, record['since']):%Y-%m-%d}",
        ),
        (
            T("template_studio.col.blocked_why", "Why"),
            " - ".join(
                part for part in (record["why"]["label"], record["details"]) if part
            ),
        ),
    )


class _Reader:
    @property
    def permissions(self) -> tuple[str, ...]:
        """What the page looks up, for `_within` to be answered."""
        try:
            giver = partner(SCOPE_POINT)
        except (ContributionError, NothingInstalled):
            return ()  # nothing composed: there is no page either
        return () if giver is None else tuple(giver.rights())

    def _filtered(self, ctx: ListContext, query: Any) -> Any:
        statement = _statement(ctx)
        why = query.filter_value("why")
        if why in _LIFTABLE:
            statement = statement.where(CommunicationSuppression.reason == why)
        needle = (query.search or "").strip()
        if needle:
            statement = statement.where(
                or_(
                    CommunicationSuppression.address.icontains(needle, autoescape=True),
                    Party.display_name.icontains(needle, autoescape=True),
                )
            )
        return statement

    def _window(
        self, ctx: ListContext, query: Any, offset: int, limit: int
    ) -> list[dict[str, Any]]:
        column = (
            CommunicationSuppression.address
            if query.sort_by == "address"
            else CommunicationSuppression.created_at
        )
        ordered = column.asc() if query.sort_dir == "asc" else column.desc()
        found = ctx.db.execute(
            self._filtered(ctx, query)
            .order_by(ordered, CommunicationSuppression.id)
            .offset(offset)
            .limit(limit)
        ).all()
        return [_named(ctx, _shown(row, name)) for row, name in found]

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return self._window(ctx, query, query.offset, query.per_page)

    def count(self, ctx: ListContext, query: Any) -> int:
        held = self._filtered(ctx, query).subquery()
        return ctx.db.scalar(select(func.count()).select_from(held)) or 0

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[dict[str, Any]]:
        return self._window(ctx, query, 0, limit)

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return [row["id"] for row in self.rows(ctx, query, limit=limit)]

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        wanted = {found for found in map(_uuid, ids) if found is not None}
        found = ctx.db.execute(
            _statement(ctx).where(CommunicationSuppression.id.in_(wanted))
        ).all()
        return {str(row.id): _named(ctx, _shown(row, name)) for row, name in found}


def _held(ctx: ListContext, record_id: str) -> CommunicationSuppression | None:
    """The block as it stands now, its row locked."""
    wanted = _uuid(record_id)
    if wanted is None:
        return None
    return ctx.db.scalar(
        select(CommunicationSuppression)
        .where(
            CommunicationSuppression.tenant_id == ctx.tenant_id,
            CommunicationSuppression.id == wanted,
            _within(ctx),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _version(reason: str) -> str:
    return reason


def _read(ctx: ListContext, record_id: str) -> str | None:
    row = _held(ctx, record_id)
    if row is None or row.scope != SCOPE_ALL or row.reason not in _LIFTABLE:
        return None
    return _version(row.reason)


def _counts(ctx: ListContext, record: Mapping[str, Any]) -> Mapping[str, int]:
    said = receipts_for_address(
        ctx.db,
        ctx.tenant_id,
        channel=str(record["channel"]),
        address=str(record["address"]),
    )
    bad = (DELIVERY_BOUNCED, DELIVERY_COMPLAINT)
    return {"reports": sum(1 for receipt in said if receipt.status in bad)}


def _write_again(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    # asked again under the lock: a complaint that arrived since is not opened
    row = _held(ctx, record_id)
    if row is None or row.scope != SCOPE_ALL or row.reason not in _LIFTABLE:
        raise ActionRefused(_NOT_HERE)
    try:
        # never `unsuppress`: the row stays and advertising stays blocked
        restore_transactional(
            ctx.db, ctx.tenant_id, channel=row.channel, address=row.address
        )
    except ConsentError as error:
        raise ActionRefused(_NOT_HERE) from error


def column(key: str, label: str, kind: str = "text", **how: Any) -> ColumnSpec:
    name = T(f"template_studio.col.blocked_{key}", label)
    return ColumnSpec(key, name, True, kind=kind, **how)


CATALOGUE: Final = ColumnCatalogueSpec(
    CODE,
    (
        column("address", "Address", priority=1, sortable=True),
        column("person", "Person", priority=1),
        column("channel", "Channel"),
        column("why", "Why", "status", priority=1),
        column("set_by", "Set by"),
        column("details", "Details", priority=3),
        column("since", "Since", "date", sortable=True),
    ),
    default_sort="since",
    default_direction="desc",
    page_size=25,
    page_sizes=(10, 25, 50, 100),
)

LIST: Final = ListSpec(
    code=CODE,
    title=T("template_studio.list.blocked_addresses", "Blocked addresses"),
    route="blocked_addresses",
    read=READ,
    columns=CODE,
    reader=_Reader(),
    version=VersionSpec(of=lambda row: _version(row["reason_code"]), read=_read),
    filters=(
        FilterSpec(
            "why",
            T("template_studio.filter.why", "Why"),
            options=(
                (REASON_BOUNCE, T("template_studio.why.bounce", "Bounced")),
                (REASON_MANUAL, T("template_studio.why.manual", "Set by hand")),
            ),
        ),
    ),
    actions=(
        ActionSpec(
            "write_again",
            T("template_studio.action.write_again", "Write to it again"),
            CHANGE,
            _write_again,
            confirm=T(
                "template_studio.action.write_again.effect",
                "Messages about their service go there again. Advertising stays off.",
            ),
            counted=T(
                "template_studio.action.write_again.counted",
                "Messages about their service go there again. "
                "Advertising stays off. Reports against this address: {reports}.",
            ),
            counts=_counts,
            held=_held_said,
            unavailable=_NOT_HERE,
            refusals=(_NOT_HERE,),
            how=ActionKind.HARD,
        ),
    ),
)

__all__ = ["CATALOGUE", "LIST"]
