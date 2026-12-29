"""Legal pages: versions with a day, read by anyone where ticked, and accepted
by a customer, who reads the text on their own record before they do.

The texts are the company's: none is shipped, and a page with no published
version says so. A published version is never changed; a new one replaces it
from its day. A page can be taken down: every published version of it goes,
and stays readable to whoever accepted it. Who accepted which version, and
when, is kept.
"""

from __future__ import annotations

import enum
import html
import re
from collections.abc import Mapping
from datetime import UTC, date, datetime
from hashlib import sha256
from typing import Any, Final, cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import record_actions
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import acting, write_fields
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import DONE, Answer
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.datasets import Use
from dotmac_kernel.deps import get_db
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    action,
    choice,
    day,
    flag,
    kept,
    kind,
    link,
    moment,
    shown_to,
    steps,
    text,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import (
    STAFF,
    ActionField,
    ActionRefused,
    ActionSpec,
    FilterSpec,
    ListContext,
)
from dotmac_kernel.models import Party
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_kernel.web_surfaces import LocalizedText as T
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import and_, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from dotmac_customers import commands
from dotmac_customers.models import SCHEMA, CustomerAccount

_ACCEPTED_STAYS = "can't be undone, because what a person accepted stays on record"

#: Who may write and publish the texts.
LEGAL = "customers.legal"
#: Held by nobody: only the daily run takes that step.
REPLACE: Final = "customers.legal.replace"
AUDIT_PUBLISHED: Final = "customers.legal_version.publish"
AUDIT_TAKEN_DOWN: Final = "customers.legal_version.take_down"
_SHOWN = Use.LIST | Use.CREATE | Use.CHANGE


class LegalStatus(enum.StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    #: Taken down: offered to nobody, kept for who accepted it.
    WITHDRAWN = "withdrawn"


class LegalVersion(Record):
    """One version of one legal page."""

    __tablename__ = "customer_legal_versions"
    __kind__ = kind(
        "legal_version",
        "Legal page version",
        read="customers.read",
        change=LEGAL,
        lifecycle=steps(
            "status",
            start="draft",
            actions=(
                action(
                    "publish",
                    "Publish",
                    right=LEGAL,
                    from_states=("draft",),
                    to="published",
                    warns="Publish this version? It cannot be changed afterwards.",
                    undone_by=("can't be undone, because a newer version corrects it"),
                ),
                action(
                    "take_down",
                    "Take the page down",
                    right=LEGAL,
                    from_states=("published",),
                    to="withdrawn",
                    warns=(
                        "Take the whole page down? Every published version of it "
                        "goes, and it comes back only by publishing anew."
                    ),
                    undone_by=(
                        "can't be undone, because a version taken down stays down; "
                        "a new one is published"
                    ),
                ),
            ),
            # the text is fixed; who may read it without signing in isn't
            open={"anyone_reads": ("*",)},
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="title",
        # staff attach the paper while it is a draft; published, it is fixed
        files=True,
        ends=kept("A published version is taken down, never removed."),
    )
    __table_args__ = ({"schema": SCHEMA},)

    #: The end of the public address: /legal/<page>.
    page: Mapped[str] = text("Page", 60, uses=_SHOWN | Use.FILTER)
    title: Mapped[str] = text("Title", 200, uses=_SHOWN | Use.SEARCH)
    body: Mapped[str] = text("Text", uses=Use.PAGE | Use.CREATE | Use.CHANGE)
    effective_from: Mapped[date] = day("In force from", uses=_SHOWN)
    asks_acceptance: Mapped[bool] = flag("Customers must accept it", False, uses=_SHOWN)
    anyone_reads: Mapped[bool] = flag("Anyone may read it", False, uses=_SHOWN)
    status: Mapped[str] = choice(
        "Status", LegalStatus, default=LegalStatus.DRAFT, uses=Use.LIST | Use.FILTER
    )


class AcceptanceStatus(enum.StrEnum):
    WAITING = "waiting"
    ACCEPTED = "accepted"
    #: A newer version of the page asks instead.
    REPLACED = "replaced"


class LegalAcceptance(Record):
    """A version a customer is asked to accept, and when they did."""

    __tablename__ = "customer_legal_acceptances"
    __kind__ = kind(
        "legal_acceptance",
        "Accepted terms",
        read="customers.read",
        change=LEGAL,
        lifecycle=steps(
            "status",
            start="waiting",
            actions=(
                action(
                    "accept",
                    "Accept",
                    right="customers.manage",
                    from_states=("waiting",),
                    to="accepted",
                    warns="Accept these terms?",
                    follows=("recorded_by_staff",),
                    undone_by=_ACCEPTED_STAYS,
                ),
                # nobody presses it: the daily run does
                action(
                    "replace",
                    "No longer asked",
                    right=REPLACE,
                    from_states=("waiting",),
                    to="replaced",
                    follows=("newer_version", "taken_down"),
                    undone_by=(
                        "can't be undone, because a replaced acceptance stays on record"
                    ),
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="title",
        shown=(
            shown_to(
                CUSTOMER,
                fields=(
                    "title",
                    "effective_from",
                    "status",
                    "accepted_at",
                    "wording",
                ),
                account="account_id",
                actions=("accept",),
                # the press holds only for what their page showed
                sealed=("accept",),
                own_only="nobody accepts terms for another",
                named="Terms",
                starts_on=("accept",),
                area="documents",
                waits_for=("accept",),
            ),
        ),
        ends=kept("The proof of what somebody accepted."),
    )
    __table_args__ = ({"schema": SCHEMA},)

    account_id: Mapped[UUID] = link("customer", "Customer", uses=Use.LIST | Use.FILTER)
    version_id: Mapped[UUID] = link(
        "legal_version", "Version", uses=Use.LIST | Use.FILTER
    )
    # copies, so the customer reads them on their own record
    title: Mapped[str] = text("Terms", 200, uses=Use.LIST)
    read_at: Mapped[str] = text("Read at", 80, uses=Use.LIST)
    effective_from: Mapped[date] = day("In force from", uses=Use.LIST)
    status: Mapped[str] = choice(
        "Status",
        AcceptanceStatus,
        default=AcceptanceStatus.WAITING,
        uses=Use.LIST | Use.FILTER,
    )
    accepted_at: Mapped[datetime | None] = moment(
        "Accepted on", uses=Use.LIST | Use.SORT
    )
    reminded_at: Mapped[datetime | None] = moment("Last asked", uses=Use.PAGE)
    accepted_by: Mapped[str | None] = text("Accepted by", 200, uses=Use.LIST)
    accepted_how: Mapped[str | None] = text("How", 40, uses=Use.PAGE)
    #: A fingerprint of the text put to them. The text is read through the
    #: version, which never changes once published: it is not copied per customer.
    wording_mark: Mapped[str | None] = mapped_column(sa.String(64))


def current(db: Session, tenant_id: UUID, page: str) -> LegalVersion | None:
    """The published version in force today; None: not published."""
    return db.scalar(
        select(LegalVersion)
        .where(
            LegalVersion.tenant_id == tenant_id,
            LegalVersion.page == page,
            LegalVersion.status == LegalStatus.PUBLISHED,
            LegalVersion.effective_from
            <= company_day(db, tenant_id, datetime.now(UTC)),
        )
        .order_by(LegalVersion.effective_from.desc(), LegalVersion.created_at.desc())
        .limit(1)
    )


_BY_STAFF: Final = "Recorded by staff"
_NOT_PUBLISHED: Final = T("customers.legal.not_published", "Not published")


_CHANGED: Final = "This text was changed after it was put to you."


def _mark(body: str) -> str:
    return sha256(body.encode("utf-8")).hexdigest()


def _wording(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """The text each was asked to accept, or that it is no longer that text."""
    found = db.execute(
        select(LegalAcceptance.id, LegalAcceptance.wording_mark, LegalVersion.body)
        .join(
            LegalVersion,
            and_(
                LegalVersion.tenant_id == LegalAcceptance.tenant_id,
                LegalVersion.id == LegalAcceptance.version_id,
            ),
        )
        .where(
            LegalAcceptance.tenant_id == scope.tenant_id,
            LegalAcceptance.id.in_(ids),
        )
    )
    return {
        one: body if mark in (None, _mark(body)) else _CHANGED
        for one, mark, body in found.all()
    }


def _asked_of(
    tenant_id: UUID, account_id: UUID, version: LegalVersion
) -> LegalAcceptance:
    return LegalAcceptance(
        tenant_id=tenant_id,
        account_id=account_id,
        version_id=version.id,
        title=version.title,
        read_at=f"/legal?page={version.page}",
        effective_from=version.effective_from,
        wording_mark=_mark(version.body),
    )


def accept(
    db: Session,
    tenant_id: UUID,
    actor_id: UUID,
    account_id: UUID,
    version_id: UUID,
    *,
    how: str,
    cause: str = "",
) -> None:
    """Once per customer and version; only what is published can be accepted.
    ``cause``: recorded by staff, not pressed by the customer."""
    version = db.get(LegalVersion, version_id)
    account = db.get(CustomerAccount, account_id)
    if (
        version is None
        or version.tenant_id != tenant_id
        or version.status != LegalStatus.PUBLISHED
        or account is None
        or account.tenant_id != tenant_id
    ):
        raise ActionRefused(_NOT_PUBLISHED)
    row = db.scalar(
        select(LegalAcceptance)
        .where(
            LegalAcceptance.tenant_id == tenant_id,
            LegalAcceptance.account_id == account_id,
            LegalAcceptance.version_id == version_id,
        )
        .with_for_update()
    )
    if row is None:
        row = _asked_of(tenant_id, account_id, version)
        db.add(row)
        db.flush()  # born waiting; accepting is a step
    if row.status == AcceptanceStatus.ACCEPTED:
        return
    # nobody accepts a text other than the one they were asked about
    if row.wording_mark not in (None, _mark(version.body)):
        raise ActionRefused(_NOT_PUBLISHED)
    # imported here: the manifest stands on this file
    from dotmac_customers.manifest import module

    with acting(db, module, LegalAcceptance, "accept", cause=cause):
        row.wording_mark = _mark(version.body)
        row.status = AcceptanceStatus.ACCEPTED
        row.accepted_at = datetime.now(UTC)
        person = db.get(Party, actor_id)
        row.accepted_by = None if person is None else str(person.display_name)
        row.accepted_how = how
    commands.audit(
        db,
        TenantScope(tenant_id),
        actor_id,
        commands.AUDIT_TERMS,
        account_id,
        {"title": version.title, "from": version.effective_from.isoformat()},
    )


def _accept_step(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    # the customer's right and record are proven before this runs
    if ctx.audience == STAFF and not ctx.can("customers.manage"):
        raise ActionRefused(_NOT_PUBLISHED)
    row = ctx.db.get(LegalAcceptance, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NOT_PUBLISHED)
    if row.status != AcceptanceStatus.WAITING:
        raise ActionRefused(_NOT_PUBLISHED)
    accept(
        ctx.db,
        ctx.tenant_id,
        ctx.actor.id,
        row.account_id,
        row.version_id,
        how=_BY_STAFF if ctx.audience == STAFF else "In the portal",
    )
    return Answer(DONE, record_id, ctx.actor_id, datetime.now(UTC), str(row.status))


_PAST: Final = T("customers.legal.past", "It can't be in force from a day before today")
_NAME: Final = T(
    "customers.legal.name", "The page name takes small letters, digits and hyphens"
)
_UNREAD_PAPER: Final = T(
    "customers.legal.unread_paper",
    "Customers can't open this file from their portal: let anyone read the text, "
    "or publish it without the file",
)


def _publish_step(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    if not ctx.can(LEGAL):
        raise ActionRefused(_NOT_PUBLISHED)
    row = ctx.db.get(LegalVersion, record_id)
    if row is None or row.tenant_id != ctx.tenant_id or row.status != "draft":
        raise ActionRefused(_NOT_PUBLISHED)
    if row.effective_from < company_day(ctx.db, ctx.tenant_id, ctx.now):
        raise ActionRefused(_PAST)
    if not _PAGE_NAME.fullmatch(row.page):
        raise ActionRefused(_NAME)
    # nobody is asked to accept a paper they can't read
    if (
        row.asks_acceptance
        and not row.anyone_reads
        and _files(ctx.db, ctx.tenant_id, row.id)
    ):
        raise ActionRefused(_UNREAD_PAPER)
    # imported here: the manifest stands on this file
    from dotmac_customers.manifest import module

    with acting(ctx.db, module, LegalVersion, "publish"):
        row.status = LegalStatus.PUBLISHED
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=str(ctx.actor.id),
        action=AUDIT_PUBLISHED,
        entity_type="legal_version",
        entity_id=str(record_id),
        details={"page": row.page, "from": row.effective_from.isoformat()},
    )
    return Answer(DONE, record_id, ctx.actor_id, datetime.now(UTC), str(row.status))


def _take_down_step(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    """The page goes, not one version: an older one would come back."""
    if not ctx.can(LEGAL):
        raise ActionRefused(_NOT_PUBLISHED)
    row = ctx.db.get(LegalVersion, record_id)
    if row is None or row.tenant_id != ctx.tenant_id or row.status != "published":
        raise ActionRefused(_NOT_PUBLISHED)
    versions = ctx.db.scalars(
        select(LegalVersion)
        .where(
            LegalVersion.tenant_id == ctx.tenant_id,
            LegalVersion.page == row.page,
            LegalVersion.status == LegalStatus.PUBLISHED,
        )
        .with_for_update()
    ).all()
    for version in versions:
        version.status = LegalStatus.WITHDRAWN
    ctx.db.flush()
    # nobody is left waiting to accept what is gone
    waiting = ctx.db.scalars(
        select(LegalAcceptance)
        .where(
            LegalAcceptance.tenant_id == ctx.tenant_id,
            LegalAcceptance.version_id.in_([v.id for v in versions]),
            LegalAcceptance.status == AcceptanceStatus.WAITING,
        )
        .with_for_update()
    ).all()
    # imported here: the manifest stands on this file
    from dotmac_customers.manifest import module

    for asked in waiting:
        with acting(ctx.db, module, LegalAcceptance, "replace", cause="taken_down"):
            asked.status = AcceptanceStatus.REPLACED
            ctx.db.flush()
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=str(ctx.actor.id),
        action=AUDIT_TAKEN_DOWN,
        entity_type="legal_version",
        entity_id=str(record_id),
        details={"page": row.page, "versions": len(versions)},
    )
    return Answer(DONE, record_id, ctx.actor_id, datetime.now(UTC), str(row.status))


_STILL_ASKED: Final = T(
    "customers.legal.still_asked",
    "Customers must accept this text and it has a file: it stays open to read "
    "until a newer version replaces it or the page is taken down",
)


def _change(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """The file of a text customers must accept is not taken out of their sight."""
    row = ctx.db.get(LegalVersion, record_id, with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NOT_PUBLISHED)
    if (
        "anyone_reads" in values
        and not values["anyone_reads"]
        and row.anyone_reads
        and row.status == LegalStatus.PUBLISHED
        and row.asks_acceptance
        and not _replaced(ctx.db, row)
        and _files(ctx.db, ctx.tenant_id, row.id)
    ):
        raise ActionRefused(_STILL_ASKED)
    write_fields(LegalVersion, row, values)


def _replaced(db: Session, row: LegalVersion) -> bool:
    """A newer version of the page is in force. One still to come into force
    replaces nothing yet."""
    newer = current(db, row.tenant_id, row.page)
    return newer is not None and (newer.effective_from, newer.created_at) > (
        row.effective_from,
        row.created_at,
    )


def wire() -> None:
    """Publishing and accepting are this module's own commands."""
    record_actions.carried_by(
        LegalVersion, "publish", _publish_step, moves_value=False, inside=True
    )
    record_actions.carried_by(
        LegalVersion, "take_down", _take_down_step, moves_value=False, inside=True
    )
    record_actions.carried_by(
        LegalAcceptance,
        "accept",
        _accept_step,
        moves_value=False,
        inside=True,
        audiences=(CUSTOMER,),
    )


def _record_acceptance(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    try:
        account_id, version_id = UUID(str(record_id)), UUID(values.get("version", ""))
    except ValueError:
        raise ActionRefused(_NOT_PUBLISHED) from None
    accept(
        ctx.db,
        ctx.tenant_id,
        ctx.actor.id,
        account_id,
        version_id,
        how=_BY_STAFF,
        cause="recorded_by_staff",
    )


RECORD_ACCEPTANCE: Final = ActionSpec(
    "record_acceptance",
    T("customers.action.record_acceptance", "Record accepted terms"),
    "customers.manage",
    _record_acceptance,
    fields=(
        ActionField(
            "version",
            T("customers.legal.version", "Version"),
            "record",
            record="legal_version",
            required=True,
        ),
    ),
    refusals=(_NOT_PUBLISHED,),
)

RESOURCES: Final = (
    resource(cast(Any, LegalVersion), change=_change, refusals=(_STILL_ASKED,)),
    resource(
        cast(Any, LegalAcceptance),
        computed=(computed("wording", "The text", _wording, uses=Use.PAGE),),
        changes=False,
        # the customer's page lists by this
        filter_words=(
            FilterSpec(
                "account_id",
                T("customers.legal.filter.customer", "Customer"),
                common=False,
                record="customer",
            ),
        ),
    ),
)

public_router = APIRouter()

#: An app that composes customers opts in to these (``public_route_paths``).
PUBLIC_PATHS: Final = frozenset({"/legal", "/legal/file"})
_PAGE_NAME: Final = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


@public_router.get("/legal", response_class=HTMLResponse)
def legal_page(
    request: Request, page: str = "", db: Session = Depends(get_db)
) -> HTMLResponse:
    tenant = getattr(request.state, "tenant", None)
    version = current(db, tenant.id, page) if tenant is not None else None
    if version is None or not version.anyone_reads:
        return HTMLResponse(f"<p>{_NOT_PUBLISHED.default}</p>", status_code=404)
    title = html.escape(version.title)
    body = html.escape(version.body)
    files = "".join(
        f'<li><a href="/legal/file?page={html.escape(version.page)}&amp;id={key}">'
        f"{html.escape(name)}</a></li>"
        for key, name in _files(db, tenant.id, version.id)
    )
    return HTMLResponse(
        f'<!doctype html><meta charset="utf-8"><title>{title}</title>'
        f"<h1>{title}</h1><p>{version.effective_from:%d %B %Y}</p>"
        f'<div style="white-space:pre-wrap">{body}</div>'
        + (f"<ul>{files}</ul>" if files else "")
    )


def _record_type() -> str:
    return f"customers.{LegalVersion.__kind__.code}"


def _files(db: Session, tenant_id: UUID, version_id: UUID) -> list[tuple[UUID, str]]:
    road = record_files_road()
    if road is None or road.open_named is None:
        return []
    return list(road.open_named(db, tenant_id, _record_type(), version_id))


@public_router.get("/legal/file", response_model=None)
def legal_file(
    request: Request, page: str = "", id: str = "", db: Session = Depends(get_db)
) -> Response:
    """Only a file of the version the public page shows now."""
    tenant = getattr(request.state, "tenant", None)
    version = current(db, tenant.id, page) if tenant is not None else None
    road = record_files_road()
    try:
        file_id = UUID(id)
    except ValueError:
        return Response(status_code=404)
    if (
        tenant is None
        or version is None
        or not version.anyone_reads
        or road is None
        or road.open_take is None
    ):
        return Response(status_code=404)
    return road.open_take(db, tenant.id, _record_type(), version.id, file_id)
