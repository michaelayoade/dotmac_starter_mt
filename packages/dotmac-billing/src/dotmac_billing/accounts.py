"""Open a billing account for a customer of this app.

The account and its terms are two of billing's commands in one save, each asking
its own right. One account for a customer and currency, unless the company
allows several.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key, run_command
from dotmac_kernel.display import company_currency
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import currency
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy import func, select

from dotmac_billing import models
from dotmac_billing.account_holder import accounts_in_words
from dotmac_billing.account_terms import (
    RecordAccountTermsV1,
    get_effective_account_terms,
)
from dotmac_billing.money_commands import BillingPorts, OpenAccount, billing_commands

SEVERAL_ACCOUNTS: SettingSpec[bool] = SettingSpec(
    domain=SettingDomain("billing"),
    key="several_accounts_per_customer",
    value_type=SettingValueType("boolean"),
    default=False,
    label="A customer may have several accounts in one currency",
)
register_specs([SEVERAL_ACCOUNTS])


def open_customer_account(
    ctx: ListContext, customer_id: UUID, contract_type: str, key: str
) -> UUID:
    """The customer's account in the company's currency, prepaid or postpaid.
    Returns its id."""
    db, tenant_id = ctx.db, ctx.tenant_id
    code = company_currency(db, tenant_id)
    if not code:
        raise BadRequestError("Set the company's currency first.")
    account = models.BillingAccount
    held = list(
        db.scalars(
            select(account)
            .where(
                account.tenant_id == tenant_id,
                account.customer_id == customer_id,
                account.currency == code,
            )
            .order_by(account.external_account_ref)
        )
    )
    scope = TenantScope(tenant_id)
    opened = len(held)
    if held and all(one.closed_on is not None for one in held):
        raise ConflictError("The billing account is closed: reopen it.")
    held = [one for one in held if one.closed_on is None]
    several = bool(resolve(db, SEVERAL_ACCOUNTS, tenant_id=tenant_id))
    if held and not several:
        if len(held) > 1:
            # which of them the money belongs to is a person's decision
            words = accounts_in_words(db, tenant_id, [one.id for one in held])
            named = ", ".join(words[one.id] for one in held)
            raise ConflictError(
                f"This customer has several open accounts in {code}: {named}. "
                "Close all but one, or allow several accounts."
            )
        terms = get_effective_account_terms(
            db, scope=scope, account_id=held[0].id, at=ctx.now + timedelta(seconds=2)
        )
        if terms.contract_type.value != contract_type:
            raise ConflictError("This customer already has an account.")
        return held[0].id
    # Held once by the account's unique reference, also with two at once.
    ref = f"customer:{customer_id}" + (f":{opened + 1}" if opened else "")
    return _open_with_terms(
        ctx,
        OpenAccount(ref, code, currency(code).minor_units, customer_id),
        contract_type,
        key,
    )


def open_own_account(
    ctx: ListContext, name: str, address: str | None, contract_type: str, key: str
) -> UUID:
    """An account for who is no customer of this app, in the company's currency.
    Each press is one account: nothing says two names are one person."""
    code = company_currency(ctx.db, ctx.tenant_id)
    if not code:
        raise BadRequestError("Set the company's currency first.")
    return _open_with_terms(
        ctx,
        OpenAccount(
            f"own:{key}",
            code,
            currency(code).minor_units,
            holder_name=name,
            holder_address=address,
        ),
        contract_type,
        key,
    )


def _open_with_terms(
    ctx: ListContext, command: OpenAccount, contract_type: str, key: str
) -> UUID:
    db = ctx.db
    scope = TenantScope(ctx.tenant_id)
    commands = billing_commands(BillingPorts())
    made = run_command(
        ctx,
        commands["billing.account.create"],
        command,
        Key("form", f"{key}:account"),
    )
    # opened by another press while this one waited: its terms stand
    held = models.BillingAccountTermsVersion
    said = db.scalar(
        select(held.contract_type)
        .where(
            held.tenant_id == ctx.tenant_id,
            held.billing_account_id == made.record_id,
            held.contract_type.is_not(None),
        )
        .order_by(held.effective_from.desc(), held.recorded_at.desc())
        .limit(1)
    )
    if said is not None:
        if said != contract_type:
            raise ConflictError("This customer already has an account.")
        return made.record_id
    # Terms never start before they are recorded, by the database's clock.
    starts = db.scalar(select(func.clock_timestamp()))
    run_command(
        ctx,
        commands["billing.terms.record"],
        RecordAccountTermsV1(
            scope=scope,
            billing_account_id=made.record_id,
            effective_from=starts + timedelta(seconds=1),
            actor_ref=ctx.actor_id,
            reason="account opened",
            contract_type=contract_type,
        ),
        Key("form", f"{key}:terms"),
    )
    return made.record_id
