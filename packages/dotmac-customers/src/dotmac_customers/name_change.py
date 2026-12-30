"""A customer asks for another name; a person decides.

Accepting is the ordinary rename of the account. What was invoiced before keeps
the name frozen on it.
"""

from __future__ import annotations

import enum
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final, cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import record_actions
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import DONE, Answer
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    action,
    choice,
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
from dotmac_party import opening_rights
from sqlalchemy import select
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_customers import commands
from dotmac_customers.models import SCHEMA, CustomerAccount
from dotmac_customers.signins import someone_signs_in

READ: Final = "customers.name_change.read"
CHANGE: Final = "customers.name_change.change"


class NameChangeStatus(enum.StrEnum):
    ASKED = "asked"
    ACCEPTED = "accepted"
    REFUSED = "refused"
    WITHDRAWN = "withdrawn"


_NOT_POSSIBLE: Final = T(
    "customers.name_change.not_possible", "That isn't possible now"
)
_SAY: Final = T("customers.name_change.say", "Say the new name")
_SAME: Final = T("customers.name_change.same", "That is the name already")
_OPEN: Final = T("customers.name_change.open", "A change of name is already waiting")
_RENAMED_SINCE: Final = T(
    "customers.name_change.renamed_since",
    "The name has been changed since this was asked",
)

ASKED_NOTICE: Final = NoticeDeclaration(
    code="customers.name_change_asked",
    label="A customer asks for another name",
    variables=("name", "new_name"),
    audiences=("staff",),
    outside=(),
    sample={"name": "Ade Ltd", "new_name": "Ade Holdings Ltd"},
)
ANSWERED_NOTICE: Final = NoticeDeclaration(
    code="customers.name_change_answered",
    label="Your change of name is answered",
    variables=("new_name", "answer"),
    audiences=("customer",),
    outside=("customer",),
    sample={"new_name": "Ade Holdings Ltd", "answer": "accepted"},
)
TEXTS: Final = (
    MessageText(
        ASKED_NOTICE.code,
        "{name} asks for another name",
        "{name} asks to be called {new_name}. Accept or refuse it.",
    ),
    MessageText(
        ANSWERED_NOTICE.code,
        "Your change of name is {answer}",
        "Your request to be called {new_name} is {answer}.",
    ),
)


class NameChange(Record):
    __tablename__ = "customer_name_changes"
    __kind__ = kind(
        "name_change",
        "Change of name",
        plural="Changes of name",
        no_own_fields="a name somebody asked for",
        read=READ,
        change=CHANGE,
        lifecycle=steps(
            "status",
            start=NameChangeStatus.ASKED,
            actions=(
                action(
                    "accept",
                    "Accept",
                    right=CHANGE,
                    from_states=(NameChangeStatus.ASKED,),
                    to=NameChangeStatus.ACCEPTED,
                    undone_by="can't be undone here: ask for the old name again",
                ),
                action(
                    "refuse",
                    "Refuse",
                    right=CHANGE,
                    from_states=(NameChangeStatus.ASKED,),
                    to=NameChangeStatus.REFUSED,
                    reason=True,
                    undone_by="can't be undone, because a new request is made",
                ),
                action(
                    "withdraw",
                    "Withdraw",
                    right=CHANGE,
                    from_states=(NameChangeStatus.ASKED,),
                    to=NameChangeStatus.WITHDRAWN,
                    undone_by="can't be undone, because a new request is made",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="new_name",
        never_from_file="A customer asks for it, one at a time, about their own name.",
        shown=(
            shown_to(
                CUSTOMER,
                # never the reason staff gave
                fields=("new_name", "old_name", "status"),
                account="customer_id",
                needs="requests",
                creates=("new_name",),
                actions=("withdraw",),
                acting={"withdraw": "requests"},
                # a way back is never switched off
                always=("withdraw",),
                switches={"Customers ask for a change of name": ("create",)},
                named="Change of name",
                area="me",
            ),
        ),
        ends=kept("What was asked and how it was answered."),
    )
    __table_args__ = (
        sa.Index(
            "uq_customer_name_changes_open",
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
    new_name: Mapped[str] = text("New name", 200, uses=Use.LIST | Use.CREATE)
    old_name: Mapped[str | None] = text("Name before", 200, uses=Use.LIST)
    status: Mapped[str] = choice(
        "Status",
        NameChangeStatus,
        default=NameChangeStatus.ASKED,
        uses=Use.LIST | Use.FILTER,
    )
    reason: Mapped[str | None] = text("Why it was refused", 200, uses=Use.LIST)
    #: Who asked, as they were signed in; shown nowhere.
    asked_by: Mapped[UUID | None] = mapped_column(sa.Uuid(), nullable=True)


def _ask(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    name = " ".join(str(values.get("new_name") or "").split())[:200]
    if not name:
        raise ActionRefused(_SAY)
    customer_id = values.get("customer_id")
    account = (
        None
        if customer_id is None
        else ctx.db.get(CustomerAccount, customer_id, with_for_update=True)
    )
    if account is None or account.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NOT_POSSIBLE)
    if account.display_name == name:
        raise ActionRefused(_SAME)
    held = NameChange
    if ctx.db.scalar(
        select(held.id).where(
            held.tenant_id == ctx.tenant_id,
            held.customer_id == account.id,
            held.status == NameChangeStatus.ASKED,
        )
    ):
        raise ActionRefused(_OPEN)
    ctx.db.add(
        NameChange(
            id=record_id,
            tenant_id=ctx.tenant_id,
            customer_id=account.id,
            new_name=name,
            old_name=account.display_name,
            status=NameChangeStatus.ASKED,
            asked_by=UUID(ctx.actor_id),
        )
    )
    ctx.db.flush()
    raise_notice(
        ctx.db,
        ctx.tenant_id,
        ASKED_NOTICE.code,
        key=f"name_change:{record_id}:asked",
        values={"name": account.display_name, "new_name": name},
        audiences={"staff": [one.id for one in holders(ctx.db, ctx.tenant_id, CHANGE)]},
        now=ctx.now,
    )
    return record_id


def _tell_answer(ctx: ListContext, row: NameChange, answer: str) -> None:
    """The account's own person or company, and who asked where they still sign
    in for this account."""
    account = ctx.db.get(CustomerAccount, row.customer_id)
    if account is None:
        return
    told = [] if account.party_id is None else [account.party_id]
    if (
        row.asked_by is not None
        and row.asked_by not in told
        and someone_signs_in(ctx.db, ctx.tenant_id, account.id, person_id=row.asked_by)
    ):
        told.append(row.asked_by)
    if not told:
        return
    raise_notice(
        ctx.db,
        ctx.tenant_id,
        ANSWERED_NOTICE.code,
        key=f"name_change:{row.id}:answered",
        values={"new_name": row.new_name, "answer": answer},
        audiences={"customer": told},
        now=ctx.now,
    )


def _row(ctx: ListContext, record_id: UUID) -> NameChange:
    if not ctx.can(CHANGE):
        raise ActionRefused(_NOT_POSSIBLE)
    row = ctx.db.get(NameChange, record_id, with_for_update=True)
    if (
        row is None
        or row.tenant_id != ctx.tenant_id
        or row.status != NameChangeStatus.ASKED
    ):
        raise ActionRefused(_NOT_POSSIBLE)
    return row


def _done(ctx: ListContext, row: NameChange) -> Answer:
    ctx.db.flush()
    return Answer(DONE, row.id, ctx.actor_id, datetime.now(UTC), str(row.status))


def _accept(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    row = _row(ctx, record_id)
    account = ctx.db.get(CustomerAccount, row.customer_id, with_for_update=True)
    # staff may have renamed the customer since: the newer name stays
    if account is None or (row.old_name and account.display_name != row.old_name):
        raise ActionRefused(_RENAMED_SINCE)
    commands.rename_customer(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        actor_party_id=UUID(ctx.actor_id),
        account_id=row.customer_id,
        display_name=row.new_name,
        # a name other running records show is changed by who holds their rights
        can=ctx.can,
    )
    row.status = NameChangeStatus.ACCEPTED
    _tell_answer(ctx, row, "accepted")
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
    row = _row(ctx, record_id)
    row.status = NameChangeStatus.REFUSED
    row.reason = reason.strip()[:200] or None
    _tell_answer(ctx, row, "refused")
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
    """The customer's own way back from a typing mistake. Whose it is, the
    kernel has checked: it is shown to their account only."""
    row = ctx.db.get(NameChange, record_id, with_for_update=True)
    if (
        row is None
        or row.tenant_id != ctx.tenant_id
        or row.status != NameChangeStatus.ASKED
    ):
        raise ActionRefused(_NOT_POSSIBLE)
    row.status = NameChangeStatus.WITHDRAWN
    return _done(ctx, row)


def wire() -> None:
    """Accepting and refusing are this module's own commands."""
    for code, run in (("accept", _accept), ("refuse", _refuse)):
        record_actions.carried_by(NameChange, code, run, moves_value=False, inside=True)
    record_actions.carried_by(
        NameChange,
        "withdraw",
        _withdraw,
        moves_value=False,
        inside=True,
        audiences=(CUSTOMER,),
    )


ASKS: Final = resource(
    cast(Any, NameChange),
    create=_ask,
    sent_by=_ask,
    changes=False,
    # accepting asks what a change of the party's name asks
    asks_rights=opening_rights,
    refusals=(_NOT_POSSIBLE, _SAY, _SAME, _OPEN, _RENAMED_SINCE),
)
RESOURCES: Final = (ASKS,)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        NameChange,
        "asked_by",
        reference(
            "Asked by",
            why=(
                "The portal person who asked; they are told the answer while their "
                "sign-in sees the account."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = ["CHANGE", "READ", "RESOURCES", "NameChange", "NameChangeStatus", "wire"]
