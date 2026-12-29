"""What making a category, a policy and a rule is: the new-record form, the API
and an import all go by the module's own commands."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel import other_work
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype_resource import (
    FIELD_ERROR_WORDS,
    FieldErrors,
    OwnDetail,
    OwnSecret,
)
from dotmac_kernel.lists import ListContext
from dotmac_kernel.modules import LocalizedText
from sqlalchemy import select

from dotmac_expenses import cards, money
from dotmac_expenses.contracts import (
    AddPolicyRule,
    Beyond,
    ClaimLineDraft,
    CreateCategory,
    CreateClaim,
    CreatePolicyRevision,
    LimitAction,
    LimitPeriod,
    PolicyTarget,
)
from dotmac_expenses.models import (
    CardLine,
    CashAdvance,
    CompanyCard,
    ExpenseClaimLine,
)
from dotmac_expenses.refusals import refusals
from dotmac_expenses.service import (
    add_line_receipt,
    add_own_line,
    add_policy_rule,
    create_category,
    create_claim,
    create_policy_revision,
    drop_line_receipt,
    remove_own_line,
)


def _text(values: Mapping[str, Any], name: str) -> str:
    return str(values.get(name) or "")


def _chosen(value: Any) -> str:
    return str(getattr(value, "value", value))


def _amount(value: Any) -> Decimal | None:
    return None if value in (None, "") else Decimal(value)


def new_card(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    def uuid_of(name: str) -> UUID | None:
        return UUID(str(values[name])) if values.get(name) else None

    with refusals():
        money._allowed(ctx, cards.MANAGE_RIGHT)
        return cards.add_card(
            ctx.db,
            ctx.tenant_id,
            cards.NewCard(
                name=_text(values, "name"),
                card_kind=_chosen(values["card_kind"]),
                issuer=_text(values, "issuer"),
                last_four=_text(values, "last_four"),
                expiry_month=_text(values, "expiry_month"),
                currency_code=_text(values, "currency_code"),
                line_limit=_amount(values.get("line_limit")),
                monthly_limit=_amount(values.get("monthly_limit")),
                account_id=uuid_of("account_id"),
                bank_account_id=uuid_of("bank_account_id"),
                starts_on=values["starts_on"],
            ),
            record_id,
        ).id


def change_card(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """The card's ledger account never changes once a line is booked on it, nor
    where it is the bank account's."""
    row = ctx.db.get(CompanyCard, record_id)
    assert row is not None
    if "account_id" in values and str(values["account_id"]) != str(row.account_id):
        booked = ctx.db.scalar(
            select(CardLine.id)
            .where(
                CardLine.tenant_id == ctx.tenant_id,
                CardLine.card_id == record_id,
                CardLine.booked_day.is_not(None),
            )
            .limit(1)
        )
        if booked is not None or row.bank_account_id is not None:
            raise FieldErrors({"account_id": FIELD_ERROR_WORDS["not_offered"]})
    for name, value in values.items():
        setattr(row, name, value)


def new_category(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    row = create_category(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        command=CreateCategory(
            code=_text(values, "code"),
            name=_text(values, "name"),
            requires_receipt=bool(values.get("requires_receipt")),
            receipt_threshold=_amount(values.get("receipt_threshold")),
            max_amount_per_line=_amount(values.get("max_amount_per_line")),
            max_amount_per_claim=_amount(values.get("max_amount_per_claim")),
            over_limit=values.get("over_limit") or Beyond.REFUSE,
            missing_receipt=values.get("missing_receipt") or Beyond.REFUSE,
            tax_code=UUID(str(values["tax_code"])) if values.get("tax_code") else None,
        ),
    )
    if account := values.get("expense_account_id"):
        row.expense_account_id = UUID(str(account))
        ctx.db.flush()
    return row.id


def new_policy(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    row = create_policy_revision(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        command=CreatePolicyRevision(
            code=_text(values, "code"),
            name=_text(values, "name"),
            version=int(values.get("version") or 1),
            currency_code=_text(values, "currency_code").upper(),
            effective_from=values["effective_from"],
            effective_to=values.get("effective_to") or None,
        ),
    )
    return row.id


def new_rule(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    category = values.get("category_id")
    row = add_policy_rule(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        command=AddPolicyRule(
            policy_id=UUID(str(values["policy_id"])),
            code=_text(values, "code"),
            name=_text(values, "name"),
            target=PolicyTarget(_chosen(values["target"])),
            period=LimitPeriod(_chosen(values["period"])),
            action=LimitAction(_chosen(values["action"])),
            limit_amount=Decimal(values["limit_amount"]),
            category_id=UUID(str(category)) if category else None,
            applicability_key=_text(values, "applicability_key") or None,
            priority=int(values.get("priority") or 100),
        ),
    )
    return row.id


# --- one's own --------------------------------------------------------------


def new_own_claim(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """A draft without lines; the lines are added on its page."""
    with refusals():
        row = create_claim(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateClaim(
                reference=None,
                claimant_party_id=UUID(str(values["claimant_party_id"])),
                purpose=_text(values, "purpose"),
                claim_date=company_day(ctx.db, ctx.tenant_id, ctx.now),
                currency_code=_text(values, "currency_code").upper(),
                lines=(),
                claim_id=record_id,
            ),
            actor_reference=ctx.actor_id,
            recorded_at=ctx.now,
        )
    return row.id


def _picked(values: Mapping[str, Any], name: str) -> UUID | None:
    value = values.get(name)
    return None if value in (None, "") else UUID(str(value))


def own_advance(ctx: ListContext, record_id: UUID) -> OwnDetail:
    """What is left of their advance, once it is paid out."""
    from dotmac_expenses import money  # money's imports need the manifest

    advance = ctx.db.get(CashAdvance, record_id)
    if (
        advance is None
        or advance.tenant_id != ctx.tenant_id
        or advance.status not in ("paid_out", "settled")
    ):
        return OwnDetail()
    left = money.advance_left(ctx.db, ctx.tenant_id, advance)
    return OwnDetail(figures=(("Left", f"{left:,.2f} {advance.currency_code}"),))


def new_own_line(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    job = other_work.taken(
        ctx.db,
        ctx.tenant_id,
        UUID(ctx.actor_id),
        ExpenseClaimLine,
        values.get("other_work_name"),
        ctx.now,
    )
    with refusals():
        add_own_line(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            claim_id=UUID(str(values["claim_id"])),
            line_id=record_id,
            draft=ClaimLineDraft(
                category_id=UUID(str(values["category_id"])),
                description=_text(values, "description"),
                claimed_amount=Decimal(values["claimed_amount"]),
                expense_date=values["expense_date"],
                tax_amount=_amount(values.get("tax_amount")) or Decimal(0),
                visit_id=_picked(values, "visit_id"),
                project_id=_picked(values, "project_id"),
                vehicle_id=_picked(values, "vehicle_id"),
                notes=values.get("notes") or None,
            ),
            names={
                **{
                    key: values.get(key)
                    for key in ("visit_name", "project_name", "vehicle_name")
                },
                **job,
            },
        )
    return record_id


def own_receipt(ctx: ListContext, line_id: UUID, file_id: UUID, added: bool) -> None:
    """A file of theirs on a line is its receipt; the policy counts receipts."""
    scope = TenantScope(ctx.tenant_id)
    with refusals():
        if added:
            add_line_receipt(
                ctx.db,
                scope=scope,
                line_id=line_id,
                file_id=file_id,
                actor_party_id=UUID(ctx.actor_id),
                recorded_at=ctx.now,
            )
        else:
            drop_line_receipt(ctx.db, scope=scope, line_id=line_id, file_id=file_id)


def remove_line(ctx: ListContext, line: Any) -> None:
    with refusals():
        remove_own_line(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            claim_id=line.claim_id,
            line_id=line.id,
        )


def new_own_advance(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    with refusals():
        row = money.request_advance(
            ctx,
            person_party_id=UUID(str(values["person_party_id"])),
            purpose=_text(values, "purpose"),
            amount=Decimal(values["amount"]),
            currency_code=_text(values, "currency_code").upper(),
            record_id=record_id,
        )
    return row.id


def _part_set(part: str) -> Any:
    def is_set(ctx: ListContext, record_id: UUID) -> bool:
        row = money.payee_of(ctx.db, ctx.tenant_id, record_id)
        if row is None:
            return False
        if part == "payee_number":
            return row.account_secret_sealed is not None
        return bool(row.bank_code if part == "payee_bank" else row.account_name)

    return is_set


def _part_put(part: str) -> Any:
    def put(ctx: ListContext, record_id: UUID, value: str) -> None:
        with refusals():
            money.set_payee_part(ctx, record_id, part, value)

    return put


PAY_TO_PARTS: Mapping[str, OwnSecret] = {
    part: OwnSecret(
        LocalizedText(f"expenses.{part}", label), _part_set(part), _part_put(part)
    )
    for part, label in (
        ("payee_bank", "Bank to pay to"),
        ("payee_account_name", "Name on the account"),
        ("payee_number", "Account number"),
    )
}
