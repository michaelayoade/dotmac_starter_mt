"""The message templates, on the shared list. A row opens the template's own
page; "New template" is the list's action and writes through the service."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.entitlements import is_entitled
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    ActionSpec,
    ListContext,
    ListSpec,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from sqlalchemy import func, or_, select

from dotmac_template_studio import channel_choice, layout, service
from dotmac_template_studio.contexts import registered_contexts
from dotmac_template_studio.models import Template

CODE: Final = "template_studio.templates"
_READ: Final = "template_studio.templates.read"
_MANAGE: Final = "template_studio.templates.manage"
_BAD: Final = T(
    "template_studio.new.bad",
    "Check the context, the code (small letters, digits, hyphens) and the "
    "channel. A layout has both.",
)
_UNLICENSED: Final = T(
    "template_studio.refused.unlicensed",
    "The licence doesn't cover new templates.",
)
_TAKEN: Final = T(
    "template_studio.new.taken", "That code is already used on this channel."
)


def _uuid(raw: object) -> UUID | None:
    try:
        return UUID(str(raw))
    except ValueError:
        return None


def _state(row: Template, set_up: Mapping[str, str]) -> dict[str, str]:
    if not row.is_active:
        return {"label": "inactive", "tone": "neutral"}
    if row.channel not in set_up:
        return {"label": "no connection", "tone": "warning"}
    return {"label": "active", "tone": "positive"}


def _shown(row: Template, set_up: Mapping[str, str]) -> dict[str, Any]:
    changed = row.updated_at
    published = row.published_version
    return {
        "id": str(row.id),
        "name": row.name,
        "channel": row.channel,
        "slug": row.slug,
        "published": {"label": f"v{published}", "tone": "positive"}
        if published
        else {"label": "draft only", "tone": "neutral"},
        "state": _state(row, set_up),
        "updated": changed.replace(tzinfo=UTC) if changed.tzinfo is None else changed,
    }


class _Reader:
    def _statement(self, ctx: ListContext, query: Any) -> Any:
        statement = select(Template).where(Template.tenant_id == ctx.tenant_id)
        needle = (query.search or "").strip()
        if needle:
            statement = statement.where(
                or_(
                    Template.name.icontains(needle, autoescape=True),
                    Template.slug.icontains(needle, autoescape=True),
                )
            )
        return statement

    def _window(
        self, ctx: ListContext, query: Any, offset: int, limit: int
    ) -> list[dict[str, Any]]:
        column = {"name": Template.name, "updated": Template.updated_at}.get(
            query.sort_by, Template.slug
        )
        order = column.desc() if query.sort_dir == "desc" else column.asc()
        found = ctx.db.scalars(
            self._statement(ctx, query)
            .order_by(order, Template.channel, Template.id)
            .offset(offset)
            .limit(limit)
        )
        set_up = channel_choice.offered(ctx.db, ctx.tenant_id)
        return [_shown(row, set_up) for row in found]

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return self._window(ctx, query, query.offset, query.per_page)

    def count(self, ctx: ListContext, query: Any) -> int:
        held = self._statement(ctx, query).subquery()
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
        wanted = [found for found in map(_uuid, ids) if found is not None]
        found = ctx.db.scalars(
            select(Template).where(
                Template.tenant_id == ctx.tenant_id, Template.id.in_(wanted)
            )
        )
        set_up = channel_choice.offered(ctx.db, ctx.tenant_id)
        return {str(row.id): _shown(row, set_up) for row in found}


def _contexts(ctx: ListContext) -> Sequence[tuple[str, str]]:
    """Each send context with the placeholders an author may use in it."""
    return tuple(
        (one.name, f"{one.name}: {{{'}, {'.join(one.sorted_variables())}}}")
        for one in (*registered_contexts(), layout.layout_context())
    )


def _channels(ctx: ListContext) -> Sequence[tuple[str, str]]:
    return tuple(channel_choice.offered(ctx.db, ctx.tenant_id).items())


def _new(
    ctx: ListContext, record_id: str, values: Mapping[str, str], version: Any
) -> str:
    said = {
        key: str(values.get(key) or "").strip()
        for key in ("context", "code", "channel", "template_name")
    }
    # a new template is new use: it asks the licence, as the API does
    if not is_entitled(
        ctx.db, tenant_id=ctx.tenant_id, capability_code="template_studio.use"
    ).allowed:
        raise ActionRefused(_UNLICENSED)
    try:
        template = service.create_template(
            ctx.db,
            ctx.tenant_id,
            slug=said["code"],
            channel=said["channel"],
            context=said["context"],
            name=said["template_name"],
        )
    except ConflictError:
        raise ActionRefused(_TAKEN) from None
    except BadRequestError:
        raise ActionRefused(_BAD) from None
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_party_id=ctx.actor.id,
        actor_type="user",
        actor_id=str(ctx.actor.id),
        action="template_studio.template.create",
        entity_type="template",
        entity_id=str(template.id),
        details={
            "slug": template.slug,
            "channel": template.channel,
            "context": template.context,
        },
    )
    return str(template.id)


def _ask(name: str, label: str, kind: str = "text", **more: Any) -> ActionField:
    return ActionField(
        name, T(f"template_studio.new.{name}", label), kind, required=True, **more
    )


LIST: Final = ListSpec(
    code=CODE,
    title=T("template_studio.list.templates", "Templates"),
    route="list",
    read=_READ,
    columns=CODE,
    reader=_Reader(),
    row_page=("detail", "template_id"),
    actions=(
        ActionSpec(
            "new",
            T("template_studio.new.action", "New template"),
            _MANAGE,
            _new,
            fields=(
                _ask("context", "Send context", "select", options=_contexts),
                _ask("code", "Code", max_length=100),
                _ask("template_name", "Name", max_length=200),
                _ask("channel", "Channel", "select", options=_channels),
            ),
            refusals=(_BAD, _TAKEN),
            on="list",
        ),
    ),
)


def _column(key: str, label: str, kind: str = "text", **more: Any) -> ColumnSpec:
    return ColumnSpec(key, T(f"template_studio.column.{key}", label), kind, **more)


CATALOGUE: Final = ColumnCatalogueSpec(
    CODE,
    (
        _column("name", "Name", sortable=True),
        _column("channel", "Channel"),
        _column("slug", "Code", sortable=True, priority=3),
        _column("published", "Published", "status"),
        _column("state", "State", "status"),
        _column("updated", "Updated", "datetime", sortable=True, priority=2),
    ),
    default_sort="slug",
    default_direction="asc",
    page_size=25,
    page_sizes=(10, 25, 50, 100),
)

__all__ = ["CATALOGUE", "CODE", "LIST"]
