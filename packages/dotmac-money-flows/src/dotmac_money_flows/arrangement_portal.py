"""A customer's payment arrangements in the portal: they ask, staff agree or
refuse, and they see what is agreed and how it stands.

Postpaid only (a prepaid account has no debt), for what is overdue, within the
settings, and nothing while the switch is off. Who keeps arrangements and invoices
answers what is overdue and agrees (``ROAD_POINT``).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any, Final, cast
from uuid import UUID

from dotmac_billing import account_brief, accounts_of_customer
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Answer
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.datasets import accounts_of
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import CUSTOMER, LocalizedText
from sqlalchemy import select

from dotmac_money_flows.arrangement_records import (
    CUSTOMER_NAMES_POINT,
    FIRST_DAYS,
    MAX_PARTS,
    ArrangementAsk,
    AskState,
    portal_open,
)
from dotmac_money_flows.documents import ROAD_POINT


def _word(key: str, english: str) -> LocalizedText:
    return LocalizedText(f"money_flows.arrangement_ask.{key}", english)


OFF: Final = _word("off", "Arrangements can't be asked for here")
NOT_YOURS: Final = _word("account", "Choose one of your accounts")
THEIRS: Final = _word("theirs", "Only the customer takes their request back")
NOTHING_OVERDUE: Final = _word("nothing", "Nothing is overdue on this account")
TOO_MANY: Final = _word("parts", "Ask for fewer parts")
FIRST_DAY: Final = _word("day", "Choose an earlier day, today or later")
ONE_OPEN: Final = _word("open", "This account already has a request")
CHANGED: Final = _word(
    "changed", "What is owed or the days have changed: the customer asks again"
)
NOT_AGREED: Final = _word("not_agreed", "The arrangement can't be agreed now")
NEEDS_REASON: Final = _word("reason", "Say why it is refused")
NOT_OPEN: Final = _word("not_open", "This request is no longer open")
REFUSALS: Final = (
    OFF,
    NOT_YOURS,
    NOTHING_OVERDUE,
    TOO_MANY,
    FIRST_DAY,
    ONE_OPEN,
    CHANGED,
    NOT_AGREED,
    NEEDS_REASON,
    NOT_OPEN,
    THEIRS,
)


def own_billing_accounts(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    """The signed-in customer's billing accounts, never another's."""
    if ctx.audience != CUSTOMER:
        return ()
    source = accounts_of(ctx.audience, UUID(ctx.actor_id), "money")
    if source is None:
        return ()
    scope = TenantScope(ctx.tenant_id)
    # said by the customer's number, name and currency, never by a reference;
    # without who says names, by a count and currency
    names = _names()
    out: list[tuple[str, str]] = []
    for customer_id in ctx.db.scalars(source).all():
        said = None
        if names is not None:
            said = names.said(ctx.db, ctx.tenant_id, customer_id)
            if said is None:
                continue
        for key in accounts_of_customer(ctx.db, scope=scope, customer_id=customer_id):
            account = account_brief(ctx.db, scope=scope, account_id=key)
            if account is None:
                continue
            word = said if said is not None else str(len(out) + 1)
            out.append((str(account.id), f"{word}, {account.currency}"))
    return tuple(out)


def _names() -> Any:
    """Who says a customer's name; ``None`` where nothing is composed."""
    try:
        found = active_contributions(CUSTOMER_NAMES_POINT)
    except ContributionError:
        found = ()
    for entry in found:
        target = getattr(entry, "target", None)
        if target is not None:
            return target
    return None


def _road() -> Any:
    try:
        found = active_contributions(ROAD_POINT)
    except ContributionError:
        found = ()
    for entry in found:
        target = getattr(entry, "target", None)
        if target is not None:
            return target
    raise ActionRefused(OFF)


#: What each refusal of who keeps arrangements is to the person.
_REFUSED: Final = {
    "too_many_parts": TOO_MANY,
    "nothing_overdue": NOTHING_OVERDUE,
}


def _within(ctx: ListContext, number: int, first: date) -> None:
    """Only within the settings."""
    db, tenant_id = ctx.db, ctx.tenant_id
    if not 1 <= number <= resolve(db, MAX_PARTS, tenant_id=tenant_id):
        raise ActionRefused(TOO_MANY)
    today = company_day(db, tenant_id, ctx.now)
    latest = today + timedelta(days=resolve(db, FIRST_DAYS, tenant_id=tenant_id))
    if not today <= first <= latest:
        raise ActionRefused(FIRST_DAY)


def ask(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """A customer's request. ``customer_id`` is theirs by sign-in; the account
    must be one of that customer's."""
    if ctx.audience != CUSTOMER or not portal_open(ctx.db, ctx.tenant_id):
        raise ActionRefused(OFF)
    customer_id = UUID(str(values["customer_id"]))
    account_id = UUID(str(values.get("billing_account_id") or UUID(int=0)))
    scope = TenantScope(ctx.tenant_id)
    account = account_brief(ctx.db, scope=scope, account_id=account_id)
    if account is None or account.customer_id != customer_id:
        raise ActionRefused(NOT_YOURS)
    number = int(values.get("number_of_parts") or 0)
    first = values.get("first_day")
    if not isinstance(first, date):
        raise ActionRefused(FIRST_DAY)
    _within(ctx, number, first)
    code, asked_said = _road().quote(ctx, account_id, number, first)
    if code:
        raise ActionRefused(_REFUSED.get(code, NOT_AGREED))
    if ctx.db.scalar(
        select(ArrangementAsk.id).where(
            ArrangementAsk.tenant_id == ctx.tenant_id,
            ArrangementAsk.billing_account_id == account_id,
            ArrangementAsk.status == AskState.asked,
        )
    ):
        raise ActionRefused(ONE_OPEN)
    ctx.db.add(
        ArrangementAsk(
            id=record_id,
            tenant_id=ctx.tenant_id,
            customer_id=customer_id,
            billing_account_id=account_id,
            number_of_parts=number,
            first_day=first,
            asked_said=asked_said,
            status=AskState.asked,
            asked_at=ctx.now,
        )
    )
    ctx.db.flush()
    return record_id


def _open_ask(ctx: ListContext, record_id: UUID) -> ArrangementAsk:
    row = ctx.db.get(ArrangementAsk, record_id, with_for_update=True)
    if row is None or row.status != AskState.asked:
        raise ActionRefused(NOT_OPEN)
    return row


def agree(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: object,
    reason: str,
    day: object,
    values: Mapping[str, Any],
) -> Answer:
    """Staff agree exactly what the customer was shown."""
    row = _open_ask(ctx, record_id)
    try:
        _within(ctx, row.number_of_parts, row.first_day)
    except ActionRefused:
        raise ActionRefused(CHANGED) from None
    row.status = AskState.agreed
    refused = _road().agree(
        ctx,
        row.id,
        cast(UUID, row.billing_account_id),
        row.number_of_parts,
        row.first_day,
        row.asked_said,
    )
    if refused:
        raise ActionRefused(CHANGED if refused == "changed" else NOT_AGREED)
    ctx.db.flush()
    return Answer("done", record_id, ctx.actor_id, ctx.now, row.status.value)


def refuse(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: object,
    reason: str,
    day: object,
    values: Mapping[str, Any],
) -> Answer:
    row = _open_ask(ctx, record_id)
    if not reason.strip():
        raise ActionRefused(NEEDS_REASON)
    row.status, row.reason = AskState.refused, reason.strip()[:200]
    ctx.db.flush()
    return Answer("done", record_id, ctx.actor_id, ctx.now, row.status.value)


def withdraw(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: object,
    reason: str,
    day: object,
    values: Mapping[str, Any],
) -> Answer:
    if ctx.audience != CUSTOMER:  # the customer's own word; staff refuse instead
        raise ActionRefused(THEIRS)
    row = _open_ask(ctx, record_id)
    row.status = AskState.withdrawn
    ctx.db.flush()
    return Answer("done", record_id, ctx.actor_id, ctx.now, row.status.value)
