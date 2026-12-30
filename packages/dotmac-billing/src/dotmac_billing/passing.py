"""Money one payment passes on to another customer's account.

A part is a pair in one save: out of the payer's payment (a ``passed_on``
posting, drawn from that payment) and onto the customer's account (a payment of
its own that names the payer's). Both book against the in-between role
``passed_on``, never cash, and the part then pays the invoice it was held for. A
pair is taken back by the ordinary reversal of each step; a bounce of the
payer's payment takes every part back first, by the customer's money-back road.

What of a part lies unused (a credit note, or money taken off its invoice) goes
back to the payer: two more bookings of the same kind, the other way round, never
the reversal of a whole one. So a part **stands for** what was passed on less
what went back and what was refunded on it (`stands_for`); a bounce takes back
that and no more, and the money the customer's invoice still holds stays paid.

A part is never passed on again and never goes back to the customer in cash.
Whoever calls locks both accounts first, in the order of their ids
(`lock_accounts`).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.errors import ConflictError
from dotmac_kernel.money import Money
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_billing import holds, models
from dotmac_billing.commands import (
    ApplyAvailableCreditCommand,
    ReversePostingGroupCommand,
)
from dotmac_billing.engine import EffectLane
from dotmac_billing.errors import BillingRuleViolation

#: The source of a part's payment; its key is the line and the payer's payment.
SOURCE: Final = "billing.for_others"
#: ``(db, tenant_id, line_ref, standing)``: told in the same save when a bounce
#: took a line's part back; ``standing``: what of the line is still paid.
ON_PART_BACK: Final[list[Callable[[Session, UUID, str, Decimal], None]]] = []


@dataclass(frozen=True, slots=True, kw_only=True)
class PassOn:
    billing_account_id: UUID  # the payer's
    to_account_id: UUID
    document_id: UUID
    #: At most this much: never more than is open.
    amount: Money
    line_ref: str
    occurred_at: datetime
    #: Shown to the customer on the part, beside its own reference.
    payer_name: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class GivePartBack:
    """What lies unused on one part goes back to the payer. No amount is typed."""

    billing_account_id: UUID  # the payer's
    part_id: UUID
    occurred_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class TakePartBack:
    billing_account_id: UUID  # the payer's
    line_ref: str
    occurred_at: datetime
    source_ref: str
    reason: str


def _ref(line_ref: str, source_id: UUID) -> str:
    return f"for_others:{line_ref}:{source_id}"


def is_part(settlement: Any) -> bool:
    return getattr(settlement, "passed_from_settlement_id", None) is not None


def unused_on_parts(db: Session, scope: Any, account_id: UUID) -> Decimal:
    """What another customer passed on to this account and nothing uses. It is
    nobody's free money: only its own line draws it (`apply_available_credit`
    with that part named), and only the way back moves it."""

    if not isinstance(scope, TenantScope):
        return Decimal(0)
    seen = models.ConfirmedSettlement
    total = Decimal(0)
    for part in _parts(db, scope, seen.billing_account_id == account_id):
        total += unused_of(db, scope, part)
    return total


def drawable(
    db: Session, scope: Any, account_id: UUID, lane: Decimal, only: UUID | None
) -> Decimal:
    """Of an account's unused money, what a draw may take: what another
    customer passed on is left out (D-887). ``only``: the one payment drawn
    from; where that is a part, it draws its own."""
    if not isinstance(scope, TenantScope):
        return lane
    if only is not None:
        seen = models.ConfirmedSettlement
        if any(is_part(one) for one in _parts(db, scope, seen.id == only)):
            return lane
    return lane - unused_on_parts(db, scope, account_id)


def unused_on_parts_at(
    db: Session, scope: TenantScope, account_id: UUID, until: datetime
) -> Decimal:
    """``unused_on_parts`` as the books stood before ``until``."""
    from dotmac_billing import service

    seen = models.ConfirmedSettlement
    effect, group = models.AllocationEffect, models.PostingGroup
    total = Decimal(0)
    for part in _parts(
        db,
        scope,
        seen.billing_account_id == account_id,
        seen.occurred_at < until,
    ):
        if not service._settlement_has_active_backing(db, scope=scope, settlement=part):
            continue
        used = db.scalar(
            select(func.coalesce(func.sum(effect.amount_delta), 0))
            .join(
                group,
                (group.tenant_id == effect.tenant_id)
                & (group.id == effect.posting_group_id),
            )
            .where(
                effect.tenant_id == scope.tenant_id,
                effect.settlement_id == part.id,
                group.occurred_at < until,
            )
        )
        total += Decimal(part.amount) - Decimal(used)
    return total


def unused_of(db: Session, scope: Any, part: Any) -> Decimal:
    """What of one part nothing uses now."""
    from dotmac_billing import service

    if not service._settlement_has_active_backing(db, scope=scope, settlement=part):
        return Decimal(0)
    return Decimal(part.amount) - service._settlement_used(
        db, scope=scope, settlement_id=part.id
    )


def _gone(db: Session, scope: TenantScope, part_id: UUID) -> Decimal:
    """What left a part other than to an invoice: given back, or refunded."""
    effect = models.AllocationEffect
    return Decimal(
        db.scalar(
            select(func.coalesce(func.sum(effect.amount_delta), 0)).where(
                effect.tenant_id == scope.tenant_id,
                effect.settlement_id == part_id,
                effect.document_id.is_(None),
            )
        )
    )


def given_back(db: Session, scope: TenantScope, part_ids: list[UUID]) -> dict[Any, Any]:
    """``{part: amount}`` for those of ``part_ids`` something went back from."""
    if not part_ids:
        return {}
    effect, group = models.AllocationEffect, models.PostingGroup
    return dict(
        db.execute(
            select(effect.settlement_id, func.sum(effect.amount_delta))
            .join(
                group,
                (group.tenant_id == effect.tenant_id)
                & (group.id == effect.posting_group_id),
            )
            .where(
                effect.tenant_id == scope.tenant_id,
                effect.settlement_id.in_(part_ids),
                group.group_kind == "passed_on",
            )
            .group_by(effect.settlement_id)
        ).all()
    )


def stands_for(db: Session, scope: TenantScope, part: Any) -> Decimal:
    """How much of a part is still the payer's money on the customer: nil once
    what left the payer is reversed."""
    if not _stands(db, scope, part):
        return Decimal(0)
    return Decimal(part.amount) - _gone(db, scope, part.id)


def parts_of_line(db: Session, scope: TenantScope, line_ref: str) -> list[Any]:
    seen = models.ConfirmedSettlement
    return _parts(db, scope, seen.source_settlement_key.startswith(f"{line_ref}:"))


def line_of(part: Any) -> str:
    return str(part.source_settlement_key).rsplit(":", 1)[0]


def parts_to_give_back(db: Session, tenant_id: UUID) -> list[tuple[Any, UUID]]:
    """``(part, payer's account)`` for every part with money lying unused whose
    payer's account is open. A closed one keeps its money set aside on the part;
    the nightly list names it."""
    scope = TenantScope(tenant_id)
    seen, account = models.ConfirmedSettlement, models.BillingAccount
    effect = models.AllocationEffect
    used = (
        select(func.coalesce(func.sum(effect.amount_delta), 0))
        .where(
            effect.tenant_id == seen.tenant_id,
            effect.settlement_id == seen.id,
        )
        .correlate(seen)
        .scalar_subquery()
    )
    found = []
    for part in _parts(db, scope, seen.amount > used):
        source = db.get(seen, part.passed_from_settlement_id)
        if db.scalar(
            select(account.closed_on).where(
                account.tenant_id == tenant_id,
                account.id == source.billing_account_id,
            )
        ):
            continue
        if stands_for(db, scope, part) > 0 and unused_of(db, scope, part) > 0:
            found.append((part, source.billing_account_id))
    return found


def refuse_part(settlement: Any) -> None:
    """For every road that would move a part's money to something else."""
    if is_part(settlement):
        raise BillingRuleViolation(
            "part_money_not_free",
            "another customer paid this for one invoice; it pays nothing else",
        )


def lock_accounts(db: Session, tenant_id: UUID, ids: set[UUID]) -> dict[UUID, Any]:
    """The accounts, always in the order of their ids."""
    account = models.BillingAccount
    found = {
        row.id: row
        for row in db.scalars(
            select(account)
            .where(account.tenant_id == tenant_id, account.id.in_(ids))
            .order_by(account.id)
            .with_for_update()
        )
    }
    if set(found) != ids:
        raise BillingRuleViolation("not_found", "billing account was not found")
    return found


def _group(db: Session, scope: TenantScope, account_id: UUID, ref: str) -> Any:
    group = models.PostingGroup
    return db.scalar(
        select(group).where(
            group.tenant_id == scope.tenant_id,
            group.billing_account_id == account_id,
            group.source_ref == ref,
        )
    )


def _sources(
    db: Session, scope: TenantScope, account: Any
) -> list[tuple[Any, Decimal]]:
    """The payer's own received money that nobody uses, the oldest first."""
    from dotmac_billing import service
    from dotmac_billing.earmarks import claim_on

    seen = models.ConfirmedSettlement
    found = []
    for row in db.scalars(
        select(seen)
        .where(
            seen.tenant_id == scope.tenant_id,
            seen.billing_account_id == account.id,
            seen.currency == account.currency,
            seen.funding_lane == EffectLane.AVAILABLE_CREDIT.value,
            seen.passed_from_settlement_id.is_(None),
        )
        .order_by(seen.occurred_at, seen.id)
    ):
        if not service._settlement_has_active_backing(db, scope=scope, settlement=row):
            continue
        free = Decimal(row.amount) - service._settlement_used(
            db, scope=scope, settlement_id=row.id
        )
        if free > 0 and claim_on(db, scope, row.id) is None:
            found.append((row, free))
    return found


def pass_on(db: Session, scope: TenantScope, command: PassOn) -> Any:
    """Move up to ``amount`` of the payer's received money to the customer and
    pay the invoice with exactly that. Returns the payer's first posting."""
    from dotmac_billing import service

    locked = lock_accounts(
        db, scope.tenant_id, {command.billing_account_id, command.to_account_id}
    )
    payer = locked[command.billing_account_id]
    theirs = locked.get(command.to_account_id)
    document = service._one(
        db,
        scope=scope,
        model=service._models(scope).document,
        row_id=command.document_id,
        lock=True,
    )
    if (
        theirs is None
        or payer.id == theirs.id
        or document.billing_account_id != theirs.id
        or command.amount.currency.code != payer.currency
        or theirs.currency != payer.currency
    ):
        raise BillingRuleViolation("part_not_possible", "that part can't be paid")
    room = service._document_outstanding(db, scope=scope, document=document)
    room -= service._undischarged_frozen_withholding(
        db, scope=scope, document_id=document.id
    )
    room -= service._awaiting_credit(db, scope, document.id)
    want = min(command.amount.amount, room)
    if want <= 0:
        raise BillingRuleViolation("part_not_open", "nothing is open to pay")
    sources = _sources(db, scope, payer)
    want = min(want, sum((free for _, free in sources), Decimal(0)))
    if want <= 0:
        raise BillingRuleViolation("part_no_money", "no received money to pass on")
    first = None
    for source, free in sources:
        take = min(free, want)
        if take <= 0:
            break
        want -= take
        ref = _ref(command.line_ref, source.id)
        out = service._post_group(
            db,
            scope=scope,
            account_id=payer.id,
            kind="passed_on",
            currency=payer.currency,
            minor_units=payer.minor_units,
            source_ref=ref,
            occurred_at=command.occurred_at,
            effects=((EffectLane.AVAILABLE_CREDIT, -take),),
            allocations=(
                service._AllocationInput(
                    settlement_id=source.id,
                    document_id=None,
                    effect_kind="passed_on",
                    amount_delta=take,
                ),
            ),
        )
        first = first or out
        key = f"{command.line_ref}:{source.id}"
        part = models.ConfirmedSettlement(
            id=uuid4(),
            tenant_id=scope.tenant_id,
            billing_account_id=theirs.id,
            source_system=SOURCE,
            source_settlement_key=key,
            source_version="1",
            request_fingerprint=service.fingerprint_of(
                {"part": key, "amount": take, "to": theirs.id}
            ),
            amount=take,
            currency=theirs.currency,
            minor_units=theirs.minor_units,
            occurred_at=command.occurred_at,
            observed_at=command.occurred_at,
            confirmation_evidence=source.confirmation_evidence,
            funding_lane=EffectLane.AVAILABLE_CREDIT.value,
            paid_by="another",
            paid_by_name=command.payer_name or None,
            passed_from_settlement_id=source.id,
        )
        db.add(part)
        db.flush()
        service._claim_cash_source(db, scope=scope, settlement=part)
        service._post_group(
            db,
            scope=scope,
            account_id=theirs.id,
            kind="settlement_accepted",
            currency=theirs.currency,
            minor_units=theirs.minor_units,
            source_ref=f"settlement:{part.id}",
            occurred_at=command.occurred_at,
            effects=((EffectLane.AVAILABLE_CREDIT, take),),
            projection_hint=service.ProjectionHint(settlement_id=part.id),
        )
        service.apply_available_credit(
            db,
            scope=scope,
            command=ApplyAvailableCreditCommand(
                billing_account_id=theirs.id,
                document_id=document.id,
                amount=service._money(take, theirs.currency, theirs.minor_units),
                occurred_at=command.occurred_at,
                source_ref=f"{ref}:pay",
            ),
            _only=part.id,
        )
    holds.require_covered(db, scope, payer.id)  # held money is not passed on
    return first


def _parts(db: Session, scope: TenantScope, *where: Any) -> list[Any]:
    seen = models.ConfirmedSettlement
    return list(
        db.scalars(
            select(seen)
            .where(
                seen.tenant_id == scope.tenant_id, seen.source_system == SOURCE, *where
            )
            .order_by(seen.id)
        )
    )


def _stands(db: Session, scope: TenantScope, part: Any) -> bool:
    """While what left the payer is not reversed. Both roads back reverse it; a
    bounce books a refund on the part itself, which leaves the part's own money
    on the books."""
    seen, group = models.ConfirmedSettlement, models.PostingGroup
    source = part.passed_from_settlement_id
    payer = db.scalar(
        select(seen.billing_account_id).where(
            seen.tenant_id == scope.tenant_id, seen.id == source
        )
    )
    line_ref = line_of(part)
    out = _group(db, scope, payer, _ref(line_ref, source))
    if out is None:
        return False
    reversal = db.scalar(
        select(group.id)
        .where(group.tenant_id == scope.tenant_id, group.reverses_group_id == out.id)
        .limit(1)
    )
    return reversal is None


def _undo(db: Session, scope: TenantScope, group: Any, at: datetime, ref: str) -> Any:
    from dotmac_billing import service

    return service.reverse_posting_group(
        db,
        scope=scope,
        command=ReversePostingGroupCommand(group.id, at, f"{ref}:{group.id}"),
    )


def _back_to_payer(
    db: Session,
    scope: TenantScope,
    payer: Any,
    source_id: UUID,
    amount: Decimal,
    *,
    at: datetime,
    ref: str,
) -> Any:
    """The payer's side of money coming back from a part: onto the payment it
    left, as unused money."""
    from dotmac_billing import service

    return service._post_group(
        db,
        scope=scope,
        account_id=payer.id,
        kind="passed_on",
        currency=payer.currency,
        minor_units=payer.minor_units,
        source_ref=ref,
        occurred_at=at,
        effects=((EffectLane.AVAILABLE_CREDIT, amount),),
        allocations=(
            service._AllocationInput(
                settlement_id=source_id,
                document_id=None,
                effect_kind="passed_on",
                amount_delta=-amount,
            ),
        ),
    )


def give_back(db: Session, scope: TenantScope, command: GivePartBack) -> Any:
    """Everything that lies unused on one part goes back to who paid it. Asked
    again once it has gone, it refuses: nothing is free."""
    from dotmac_billing import service

    part = db.get(models.ConfirmedSettlement, command.part_id)
    if part is None or part.tenant_id != scope.tenant_id or not is_part(part):
        raise BillingRuleViolation("part_not_found", "no such part")
    source = db.get(models.ConfirmedSettlement, part.passed_from_settlement_id)
    if source.billing_account_id != command.billing_account_id:
        raise BillingRuleViolation("part_not_found", "no such part")
    locked = lock_accounts(
        db, scope.tenant_id, {source.billing_account_id, part.billing_account_id}
    )
    payer = locked[source.billing_account_id]
    theirs = locked[part.billing_account_id]
    if payer.closed_on is not None:
        raise BillingRuleViolation("payer_closed", "the payer's account is closed")
    amount = min(unused_of(db, scope, part), stands_for(db, scope, part))
    if amount <= 0 or not service._settlement_has_active_backing(
        db, scope=scope, settlement=source
    ):
        raise BillingRuleViolation("part_nothing_free", "nothing of this part is free")
    ref = _ref(line_of(part), source.id)
    group = models.PostingGroup
    # one pair a time; the count is read under both accounts' locks
    times = db.scalar(
        select(func.count())
        .select_from(group)
        .where(
            group.tenant_id == scope.tenant_id,
            group.billing_account_id == theirs.id,
            group.source_ref.startswith(f"{ref}:back:"),
        )
    )

    def operation(session: Session) -> dict[str, object]:
        service._post_group(
            session,
            scope=scope,
            account_id=theirs.id,
            kind="passed_on",
            currency=theirs.currency,
            minor_units=theirs.minor_units,
            source_ref=f"{ref}:back:{times}:off",
            occurred_at=command.occurred_at,
            effects=((EffectLane.AVAILABLE_CREDIT, -amount),),
            allocations=(
                service._AllocationInput(
                    settlement_id=part.id,
                    document_id=None,
                    effect_kind="passed_on",
                    amount_delta=amount,
                ),
            ),
        )
        back = _back_to_payer(
            session,
            scope,
            payer,
            source.id,
            amount,
            at=command.occurred_at,
            ref=f"{ref}:back:{times}:to",
        )
        return {"posting_group_id": str(back.id)}

    outcome = service._idempotent(
        db,
        scope=scope,
        operation_scope="billing.payment.give_part_back",
        key=f"{part.id}:{times}",
        fingerprint=service.fingerprint_of({"part": part.id, "amount": amount}),
        operation=operation,
    )
    return db.get(models.PostingGroup, UUID(str(outcome.result["posting_group_id"])))


def take_part_back(db: Session, scope: TenantScope, command: TakePartBack) -> Any:
    """Take one line's part back to the payer's unused money, by the reversal of
    each step. Refused once the customer has used the money on something else, or
    once any of it was freed or has gone back: a whole reversal would give that
    twice. Then the money is taken off the invoice, and what is freed goes back
    by itself."""
    from dotmac_billing import service

    seen = models.ConfirmedSettlement
    parts = _parts(
        db, scope, seen.source_settlement_key.startswith(f"{command.line_ref}:")
    )
    lock_accounts(
        db,
        scope.tenant_id,
        {command.billing_account_id, *(p.billing_account_id for p in parts)},
    )
    at, why = command.occurred_at, command.source_ref
    done = None
    for part in parts:
        if not _stands(db, scope, part):
            continue
        ref = _ref(command.line_ref, part.passed_from_settlement_id)
        out = _group(db, scope, command.billing_account_id, ref)
        root = _group(db, scope, part.billing_account_id, f"settlement:{part.id}")
        pay = _group(db, scope, part.billing_account_id, f"{ref}:pay")
        if out is None or root is None:
            raise BillingRuleViolation("part_not_found", "no such part")
        if _gone(db, scope, part.id) or (
            pay is not None and unused_of(db, scope, part)
        ):
            raise BillingRuleViolation(
                "part_changed", "some of this part was freed or has gone back"
            )
        # used: by the payment this part made, or freed by a credit note since
        if pay is not None and service._settlement_used(
            db, scope=scope, settlement_id=part.id
        ):
            _undo(db, scope, pay, at, why)
        if service._settlement_used(db, scope=scope, settlement_id=part.id):
            raise BillingRuleViolation(
                "part_used", "the customer has used this money since"
            )
        _undo(db, scope, root, at, why)
        done = _undo(db, scope, out, at, why)
    if done is None:
        raise BillingRuleViolation("part_not_found", "nothing of this line stands")
    return done


def standing_parts(db: Session, scope: Any, settlement_id: UUID) -> list[Any]:
    """The parts of this payment that still stand for something: what a bounce of
    it takes back, by whichever road it is recorded."""
    if not isinstance(scope, TenantScope):
        return []
    seen = models.ConfirmedSettlement
    return [
        part
        for part in _parts(db, scope, seen.passed_from_settlement_id == settlement_id)
        if stands_for(db, scope, part) > 0
    ]


def _paid_by_part(db: Session, scope: TenantScope, part_id: UUID) -> tuple[str, ...]:
    document, effect = models.BillingDocument, models.AllocationEffect
    return tuple(
        db.scalars(
            select(document.document_number)
            .join(
                effect,
                (effect.tenant_id == document.tenant_id)
                & (effect.document_id == document.id),
            )
            .where(
                document.tenant_id == scope.tenant_id,
                effect.settlement_id == part_id,
                effect.amount_delta > 0,
            )
            .distinct()
            .order_by(document.document_number)
        )
    )


def lock_for_bounce(db: Session, scope: Any, settlement_id: UUID) -> None:
    """Every account a bounce of this payment touches, the payer's included, in
    the order of their ids and before any of them is locked by itself. Called
    again with all of them held, it changes nothing."""
    if not isinstance(scope, TenantScope):
        return
    seen = models.ConfirmedSettlement
    own = db.scalar(
        select(seen.billing_account_id).where(
            seen.tenant_id == scope.tenant_id, seen.id == settlement_id
        )
    )
    if own is None:
        return  # no such payment: whoever asked says so

    def touched() -> set[UUID]:
        parts = _parts(db, scope, seen.passed_from_settlement_id == settlement_id)
        return {own, *(p.billing_account_id for p in parts)}

    held = touched()
    lock_accounts(db, scope.tenant_id, held)
    # read again under the payer's lock: no part can be made from here on
    if late := touched() - held:
        if min(late) < max(held):  # taking it now would be out of order
            raise ConflictError(
                "The records changed. Try again.", code="record_changed"
            )
        lock_accounts(db, scope.tenant_id, late)


def take_back_missing(
    db: Session,
    scope: Any,
    settlement_id: UUID,
    missing: Decimal,
    *,
    already_gone: str,
    occurred_at: datetime,
    source_ref: str,
    **money_back_ports: Any,
) -> None:
    """Money that left the provider already is more than the payer's own: take
    what is missing from the parts, the newest first. A part is taken in part
    where that is enough. ``source_ref`` names one return, so a second return
    of the same payment books its own entries."""
    if not isinstance(scope, TenantScope):
        return
    for part in sorted(
        standing_parts(db, scope, settlement_id),
        key=lambda one: (one.occurred_at, str(one.id)),
        reverse=True,
    ):
        take = min(stands_for(db, scope, part), missing)
        if take <= 0:
            continue
        missing -= take
        _take_part(
            db,
            scope,
            settlement_id,
            part,
            take,
            already_gone=already_gone,
            occurred_at=occurred_at,
            source_ref=source_ref,
            ref_tail=source_ref,
            **money_back_ports,
        )


def _take_part(
    db: Session,
    scope: TenantScope,
    settlement_id: UUID,
    part: Any,
    take: Decimal,
    *,
    already_gone: str,
    occurred_at: datetime,
    source_ref: str,
    ref_tail: str,
    **money_back_ports: Any,
) -> None:
    """``take`` of one part goes back to the payer and is refunded from the
    part. All of a part nothing left before: the payer's step is reversed."""
    from dotmac_billing import money_back, service

    seen = models.ConfirmedSettlement
    line_ref = line_of(part)
    payer_id = db.scalar(
        select(seen.billing_account_id).where(
            seen.tenant_id == scope.tenant_id, seen.id == settlement_id
        )
    )
    out = _group(db, scope, payer_id, _ref(line_ref, settlement_id))
    whole = take == Decimal(part.amount)
    amount = service._money(take, part.currency, part.minor_units)
    paid = _paid_by_part(db, scope, part.id)  # before it is taken off
    money_back.give_money_back(
        db,
        scope=scope,
        settlement_id=part.id,
        amount=amount,
        occurred_at=occurred_at,
        source_ref=f"{source_ref}:part:{part.id}",
        never_came_in=already_gone != money_back.GAVE_BACK,
        already_gone=already_gone,
        may_free_set_aside=True,
        of_a_part=True,
        **money_back_ports,
    )
    if not whole:
        payer = lock_accounts(db, scope.tenant_id, {payer_id})[payer_id]
        _back_to_payer(
            db,
            scope,
            payer,
            settlement_id,
            take,
            at=occurred_at,
            ref=f"{_ref(line_ref, settlement_id)}:back:{ref_tail}",
        )
    else:
        _undo(db, scope, out, occurred_at, source_ref)
    # the customer is told from their own part that the invoice is open again;
    # where the money left already, whoever records it sends the messages
    if not already_gone:
        money_back.tell_bounced(
            db,
            scope.tenant_id,
            part.billing_account_id,
            money_back.BounceV1(part.id, amount, occurred_at, paid, ()),
        )
    standing = sum(
        (stands_for(db, scope, one) for one in parts_of_line(db, scope, line_ref)),
        Decimal(0),
    )
    for told in ON_PART_BACK:
        told(db, scope.tenant_id, line_ref, standing)


def take_back_for_bounce(
    db: Session,
    scope: Any,
    settlement_id: UUID,
    *,
    occurred_at: datetime,
    source_ref: str,
    **money_back_ports: Any,
) -> None:
    """The payer's payment did not come in: every part of it goes back first. The
    customer's used days are charged to the customer, as for any bounce."""
    if not isinstance(scope, TenantScope):
        return
    for part in standing_parts(db, scope, settlement_id):
        _take_part(
            db,
            scope,
            settlement_id,
            part,
            # what stands, never what was first passed on
            stands_for(db, scope, part),
            already_gone="",
            occurred_at=occurred_at,
            source_ref=source_ref,
            ref_tail="bounce",
            **money_back_ports,
        )


__all__ = [
    "ON_PART_BACK",
    "SOURCE",
    "GivePartBack",
    "PassOn",
    "TakePartBack",
    "give_back",
    "given_back",
    "is_part",
    "line_of",
    "lock_accounts",
    "lock_for_bounce",
    "parts_of_line",
    "parts_to_give_back",
    "pass_on",
    "standing_parts",
    "stands_for",
    "take_back_for_bounce",
    "take_back_missing",
    "take_part_back",
    "unused_of",
    "drawable",
    "unused_on_parts",
    "unused_on_parts_at",
]
