"""A customer asks for their account to be deleted; staff close it and answer.

Nothing is erased, and no step here closes anything: the account is closed by its
own steps, and records the law and the books need are kept. Asked from the
customer's own account only, never by a contact of a company.
"""

from __future__ import annotations

import enum
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final, cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import record_actions
from dotmac_kernel.audit_record import acting
from dotmac_kernel.commands import DONE, Answer
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    action,
    choice,
    helped,
    kept,
    kind,
    link,
    reference,
    shown_to,
    steps,
    text,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.person_now import holders
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_customers.contracts import AccountStatus
from dotmac_customers.models import SCHEMA, CustomerAccount

READ: Final = "customers.deletion.read"
CHANGE: Final = "customers.deletion.change"


class DeletionStatus(enum.StrEnum):
    ASKED = "asked"
    CLOSED = "closed"
    REFUSED = "refused"
    WITHDRAWN = "withdrawn"


_NOT_POSSIBLE: Final = T("customers.deletion.not_possible", "That isn't possible now")
_OPEN: Final = T("customers.deletion.open", "Your request is waiting already")
_NOT_CLOSED: Final = T(
    "customers.deletion.not_closed",
    "The account is still open: close it on the customer first",
)

ASKED_NOTICE: Final = NoticeDeclaration(
    code="customers.deletion_asked",
    label="A customer asks for their account to be deleted",
    variables=("name",),
    audiences=("staff",),
    outside=(),
    sample={"name": "Ade Bello"},
)
ANSWERED_NOTICE: Final = NoticeDeclaration(
    code="customers.deletion_answered",
    label="Your request to delete your account is answered",
    variables=("answer",),
    audiences=("customer",),
    outside=("customer",),
    sample={"answer": "the account is closed"},
)
TEXTS: Final = (
    MessageText(
        ASKED_NOTICE.code,
        "{name} asks for their account to be deleted",
        "{name} asks for their account to be deleted. Close it by its own steps, "
        "then answer the request.",
    ),
    MessageText(
        ANSWERED_NOTICE.code,
        "About your request to delete your account",
        "About your request to delete your account: {answer}. What we hold about "
        "you is not erased by this.",
    ),
)


class DeletionRequest(Record):
    __tablename__ = "customer_deletion_requests"
    __kind__ = kind(
        "account_deletion",
        "Request to delete an account",
        plural="Requests to delete an account",
        no_own_fields="a wish somebody had",
        read=READ,
        change=CHANGE,
        lifecycle=steps(
            "status",
            start=DeletionStatus.ASKED,
            actions=(
                action(
                    "closed",
                    "Account is closed",
                    right=CHANGE,
                    from_states=(DeletionStatus.ASKED,),
                    to=DeletionStatus.CLOSED,
                    undone_by="can't be undone here: the account has its own steps",
                ),
                action(
                    "refuse",
                    "Refuse",
                    right=CHANGE,
                    from_states=(DeletionStatus.ASKED,),
                    to=DeletionStatus.REFUSED,
                    reason=True,
                    undone_by="can't be undone, because a new request is made",
                ),
                action(
                    "withdraw",
                    "Withdraw",
                    right=CHANGE,
                    from_states=(DeletionStatus.ASKED,),
                    to=DeletionStatus.WITHDRAWN,
                    undone_by="can't be undone, because a new request is made",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="status",
        never_from_file="A customer asks for it, about their own account.",
        shown=(
            shown_to(
                CUSTOMER,
                # never the reason staff gave
                fields=("note", "status"),
                account="customer_id",
                creates=("note",),
                actions=("withdraw",),
                always=("withdraw",),
                switches={"Customers ask for their account to be deleted": ("create",)},
                own_only="nobody asks to delete another's account",
                named="Ask to delete my account",
                area="me",
            ),
        ),
        ends=kept("What was asked and how it was answered."),
    )
    __table_args__ = (
        sa.Index(
            "uq_customer_deletion_requests_open",
            "tenant_id",
            "customer_id",
            unique=True,
            postgresql_where=sa.text("status = 'asked'"),
            sqlite_where=sa.text("status = 'asked'"),
        ),
        {"schema": SCHEMA},
    )

    customer_id: Mapped[UUID] = link(
        "customer", "Customer", uses=Use.LIST | Use.CREATE | Use.FILTER
    )
    note: Mapped[str | None] = helped(
        text("Anything we should know", 500, uses=Use.LIST | Use.CREATE),
        "The customer and our staff both read this.",
    )
    status: Mapped[str] = choice(
        "Status",
        DeletionStatus,
        default=DeletionStatus.ASKED,
        uses=Use.LIST | Use.FILTER,
    )
    reason: Mapped[str | None] = text("Why it was refused", 200, uses=Use.LIST)
    #: Who asked, as they were signed in; shown nowhere.
    asked_by: Mapped[UUID | None] = mapped_column(sa.Uuid(), nullable=True)


def _ask(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    customer_id = values.get("customer_id")
    account = (
        None
        if customer_id is None
        else ctx.db.get(CustomerAccount, customer_id, with_for_update=True)
    )
    if (
        account is None
        or account.tenant_id != ctx.tenant_id
        or account.status == AccountStatus.CLOSED
    ):
        raise ActionRefused(_NOT_POSSIBLE)
    held = DeletionRequest
    if ctx.db.scalar(
        select(held.id).where(
            held.tenant_id == ctx.tenant_id,
            held.customer_id == account.id,
            held.status == DeletionStatus.ASKED,
        )
    ):
        raise ActionRefused(_OPEN)
    ctx.db.add(
        DeletionRequest(
            id=record_id,
            tenant_id=ctx.tenant_id,
            customer_id=account.id,
            note=str(values.get("note") or "").strip()[:500] or None,
            status=DeletionStatus.ASKED,
            asked_by=UUID(ctx.actor_id),
        )
    )
    ctx.db.flush()
    raise_notice(
        ctx.db,
        ctx.tenant_id,
        ASKED_NOTICE.code,
        key=f"account_deletion:{record_id}:asked",
        values={"name": account.display_name},
        audiences={"staff": [one.id for one in holders(ctx.db, ctx.tenant_id, CHANGE)]},
        now=ctx.now,
    )
    return record_id


def _waiting(ctx: ListContext, record_id: UUID) -> DeletionRequest:
    row = ctx.db.get(DeletionRequest, record_id, with_for_update=True)
    if (
        row is None
        or row.tenant_id != ctx.tenant_id
        or row.status != DeletionStatus.ASKED
    ):
        raise ActionRefused(_NOT_POSSIBLE)
    return row


def _done(ctx: ListContext, row: DeletionRequest) -> Answer:
    ctx.db.flush()
    return Answer(DONE, row.id, ctx.actor_id, datetime.now(UTC), str(row.status))


def _answer(ctx: ListContext, row: DeletionRequest, answer: str) -> None:
    account = ctx.db.get(CustomerAccount, row.customer_id)
    if account is None or account.party_id is None:
        return
    raise_notice(
        ctx.db,
        ctx.tenant_id,
        ANSWERED_NOTICE.code,
        key=f"account_deletion:{row.id}:answered",
        values={"answer": answer},
        audiences={"customer": [account.party_id]},
        now=ctx.now,
    )


def _closed(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    if not ctx.can(CHANGE):
        raise ActionRefused(_NOT_POSSIBLE)
    row: DeletionRequest = _waiting(ctx, record_id)
    account = ctx.db.get(CustomerAccount, row.customer_id)
    if account is None or account.status != AccountStatus.CLOSED:
        raise ActionRefused(_NOT_CLOSED)
    # imported here: the manifest stands on this file
    from dotmac_customers.manifest import module

    with acting(ctx.db, module, DeletionRequest, "closed"):
        row.status = DeletionStatus.CLOSED
    _answer(ctx, row, "the account is closed")
    return _done(ctx, row)


def _refuse(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    if not ctx.can(CHANGE):
        raise ActionRefused(_NOT_POSSIBLE)
    row: DeletionRequest = _waiting(ctx, record_id)
    # imported here: the manifest stands on this file
    from dotmac_customers.manifest import module

    with acting(ctx.db, module, DeletionRequest, "refuse"):
        row.status = DeletionStatus.REFUSED
    row.reason = reason.strip()[:200] or None
    _answer(ctx, row, "it was not done, contact us")
    return _done(ctx, row)


def _withdraw(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    """Whose it is, the kernel has checked: it is shown to their account only."""
    row: DeletionRequest = _waiting(ctx, record_id)
    # imported here: the manifest stands on this file
    from dotmac_customers.manifest import module

    with acting(ctx.db, module, DeletionRequest, "withdraw"):
        row.status = DeletionStatus.WITHDRAWN
    return _done(ctx, row)


def wire() -> None:
    """The steps are this module's own commands."""
    for code, run in (("closed", _closed), ("refuse", _refuse)):
        record_actions.carried_by(
            DeletionRequest, code, run, moves_value=False, inside=True
        )
    record_actions.carried_by(
        DeletionRequest,
        "withdraw",
        _withdraw,
        moves_value=False,
        inside=True,
        audiences=(CUSTOMER,),
    )


ASKS: Final = resource(
    cast(Any, DeletionRequest),
    create=_ask,
    sent_by=_ask,
    changes=False,
    refusals=(_NOT_POSSIBLE, _OPEN, _NOT_CLOSED),
)
RESOURCES: Final = (ASKS,)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        DeletionRequest,
        "asked_by",
        reference(
            "Asked by",
            why="The portal person who asked for the deletion.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = [
    "CHANGE",
    "READ",
    "RESOURCES",
    "DeletionRequest",
    "DeletionStatus",
    "wire",
]
