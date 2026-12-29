"""'This is …': the sender of a conversation is somebody already known. Where
their address sits on a second person, Party's own join puts the two together;
where nobody has it yet, it goes to the person picked. The preview says which.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ActionRefused, ListContext, Worked
from dotmac_kernel.models import Party, PortalAccess
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import (
    PartyChangeRefused,
    PartyInvariantError,
    PartyNotFound,
    add_contact_value,
    address_holders,
    mark_claimed,
    merge,
    normalised,
    opening,
    running,
    through_any,
    visible_parties,
    ways_seen,
)
from sqlalchemy.orm import Session

from dotmac_inbox.lifecycle import Direction
from dotmac_inbox.models import Conversation
from dotmac_inbox.screens import commands, ports
from dotmac_inbox.screens.channels import contact_form

REFUSED = {
    "no_address": T(
        "inbox.refused.same.no_address",
        "This conversation has no phone or e-mail to go by.",
    ),
    "unseen": T("inbox.refused.same.unseen", "Pick somebody you may see."),
    "several": T(
        "inbox.refused.same.several",
        "Several people have this address. Join them on the doubles page first.",
    ),
    "already": T("inbox.refused.same.already", "They have this address already."),
    "rights": T("inbox.refused.same.rights", "You may not change one of them."),
    "differ": T("inbox.refused.same.differ", "These two can't be made one."),
    "why": T("inbox.refused.same.why", "Say why."),
    "two_customers": T(
        "inbox.refused.same.two_customers",
        "Both hold a customer account. Join them on the doubles page.",
    ),
    "signs_in": T(
        "inbox.refused.same.signs_in",
        "They sign in themselves. Join them on the doubles page.",
    ),
}


def has_address(record: Mapping[str, Any]) -> bool:
    return bool(
        record.get("contact") and contact_form(str(record.get("channel") or ""))
    )


def _holders(db: Session, tenant_id: UUID, form: str, contact: str) -> list[UUID]:
    try:
        value = normalised(form, contact)
    except ValueError:
        raise ActionRefused(REFUSED["no_address"]) from None
    return list(
        db.scalars(
            sa.select(Party.id)
            .where(
                Party.tenant_id == tenant_id,
                Party.id.in_(address_holders(tenant_id, value, proved_only=False)),
                Party.is_active.is_(True),
            )
            .limit(3)
        )
    )


def _asked(
    ctx: ListContext, row: Conversation | None, values: Mapping[str, Any]
) -> tuple[Conversation, str, Party, Party | None]:
    """The conversation, how its address is kept, the person picked, and the
    second person who has the address now (none: nobody has it)."""
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(commands.REFUSED["gone"])
    form = contact_form(row.channel)
    if not (form and row.contact):
        raise ActionRefused(REFUSED["no_address"])
    chosen = values.get("who")
    seen = visible_parties(ctx.db, ctx.tenant_id, ctx.can)
    if not chosen or UUID(str(chosen)) not in seen:
        raise ActionRefused(REFUSED["unseen"])
    keep_id = UUID(str(chosen))
    holders = _holders(ctx.db, ctx.tenant_id, form, row.contact)
    others = [one for one in holders if one != keep_id]
    if len(others) > 1:
        raise ActionRefused(REFUSED["several"])
    if not others and keep_id in holders:
        raise ActionRefused(REFUSED["already"])
    keep = ctx.db.get(Party, keep_id)
    other = ctx.db.get(Party, others[0]) if others else None
    assert keep is not None
    if other is not None:
        _only_a_sender(ctx, keep, other)
    return row, form, keep, other


def _only_a_sender(ctx: ListContext, keep: Party, other: Party) -> None:
    """What is more than a recognised sender is two people or two customers
    made one, and is not decided from a conversation."""
    port = ports.customer_port()
    if port is not None and all(
        port.accounts_of_party(ctx.db, ctx.tenant_id, one.id) for one in (keep, other)
    ):
        raise ActionRefused(REFUSED["two_customers"])
    if ctx.db.scalar(
        sa.select(PortalAccess.id)
        .where(
            PortalAccess.tenant_id == ctx.tenant_id,
            PortalAccess.party_id == other.id,
            PortalAccess.is_active.is_(True),
        )
        .limit(1)
    ):
        raise ActionRefused(REFUSED["signs_in"])


def _moving(ctx: ListContext, row: Conversation, other: Party) -> list[list[str]]:
    """What hangs on the second person, counted; only what this person may see."""
    db, tenant_id = ctx.db, ctx.tenant_id
    ways = ways_seen(tenant_id, ended=True).subquery()
    values = list(
        db.scalars(
            sa.select(ways.c.value).where(ways.c.party_id == other.id).distinct()
        )
    )
    said = [["Addresses and phones, then not confirmed", str(len(values))]]
    conversations = db.scalar(
        sa.select(sa.func.count(Conversation.id)).where(
            Conversation.tenant_id == tenant_id,
            sa.func.lower(Conversation.contact).in_(
                {v.lower() for v in (*values, row.contact or "")}
            ),
        )
    )
    said.append(["Conversations from these addresses", str(conversations or 0)])
    unseen = False
    for opener in opening(db, tenant_id, other.id):
        if not ctx.can(opener.read_right):
            unseen = True
            continue
        theirs = running(opener, tenant_id).subquery()
        count = db.scalar(
            sa.select(sa.func.count())
            .select_from(theirs)
            .where(theirs.c[opener.party_column] == other.id)
        )
        said.append([f"Records: {opener.code.replace('_', ' ')}", str(count or 0)])
    customers = ports.customer_port()
    tickets = ports.ticket_port()
    if customers is not None and tickets is not None and ctx.can("ticketing.read"):
        accounts = customers.accounts_of_party(db, tenant_id, other.id)
        if accounts:
            count = tickets.count_of(db, tenant_id, accounts)
            said.append(["Tickets of those accounts", str(count)])
    if unseen:
        said.append(["And records you can't see", ""])
    return said


def _answer(ctx: ListContext, row: Conversation, keep: Party, other: Any) -> Worked:
    rows = [["Address of this conversation, not confirmed", row.contact or ""]]
    if other is None:
        rows.append(["Added to", keep.display_name])
    else:
        seen = visible_parties(ctx.db, ctx.tenant_id, ctx.can)
        name = other.display_name if other.id in seen else "another person"
        rows.append(["Joined, for good, and switched off", name])
        rows.append(["Into", keep.display_name])
        rows.extend(_moving(ctx, row, other))
    rows.append(["Sent to a not confirmed address", "nothing"])
    return Worked(columns=("What moves", "How many"), rows=tuple(map(tuple, rows)))


def preview(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Worked:
    row, _, keep, other = _asked(
        ctx, ctx.db.get(Conversation, UUID(str(record_id))), values
    )
    return _answer(ctx, row, keep, other)


def same_contact(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    why = str(values.get("why") or "").strip()
    if not why:
        raise ActionRefused(REFUSED["why"])
    row, form, keep, other = _asked(ctx, commands.locked(ctx, record_id), values)
    confirm_worked()
    scope = TenantScope(ctx.tenant_id)
    try:
        if other is not None:
            mark_claimed(ctx.db, ctx.tenant_id, other.id)
            merge(
                ctx.db,
                scope=scope,
                can=ctx.can,
                actor=ctx.actor.id,
                keep_id=keep.id,
                drop_id=other.id,
                reason=why,
            )
        else:
            add_contact_value(
                ctx.db,
                scope=scope,
                can=ctx.can,
                actor=ctx.actor.id,
                through=through_any(ctx.db, ctx.tenant_id, keep.id, ctx.can),
                party_id=keep.id,
                channel=form,
                value=row.contact or "",
                claimed=True,
            )
    except PartyChangeRefused:
        raise ActionRefused(REFUSED["rights"]) from None
    except (PartyNotFound, PartyInvariantError, ValueError):
        raise ActionRefused(REFUSED["differ"]) from None
    commands._write(
        ctx.db,
        ctx.tenant_id,
        row,
        Direction.INTERNAL,
        f"This is {keep.display_name}: {why}",
        ref=str(ctx.key or uuid4()),
        author=ctx.actor.id,
        at=ctx.now,
    )
    ctx.db.flush()
