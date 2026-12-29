"""Telling a person that their claim or advance was paid (the ``notices``
extra). ``with_paid_notices(manifest)`` composes it onto the manifest the
application takes. The amount is in neither title nor text."""

from __future__ import annotations

import logging
from dataclasses import replace
from hashlib import sha256
from typing import Final
from uuid import UUID

from dotmac_approvals import approved_by
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.employment import has_left
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.person_now import holders
from dotmac_kernel.role_rights import current_staff
from dotmac_template_studio import (
    NOTICE_POINT,
    RECIPIENT_POINT,
    NoticeType,
    RecipientSource,
    raise_notice,
    reach_address,
)
from sqlalchemy.orm import Session

from dotmac_expenses import cards, claim_expiry, claim_received, leaver_returns, money
from dotmac_expenses.advance_approval import ADVANCE_APPROVE_PERMISSION
from dotmac_expenses.claim_received import SameReceipt
from dotmac_expenses.claim_records import ClaimReceived
from dotmac_expenses.models import CashAdvance, ExpenseClaim

logger = logging.getLogger(__name__)

PRIVATE: Final = NoticeType(
    code="expenses.private_card",
    label="Card spending of yours is to be paid back",
    variables=("number", "amount"),
    audiences=("payee",),
    outside=(),
    channels=("screen", "email"),
    sample={"number": "ADV-1", "amount": "NGN 4,000.00"},
    own_money=True,
)

PAID_TWICE: Final = NoticeType(
    code="expenses.paid_twice",
    label="Money paid to you twice is to be paid back",
    variables=("number", "amount"),
    audiences=("payee",),
    outside=(),
    channels=("screen", "email"),
    sample={"number": "ADV-1", "amount": "NGN 4,000.00"},
    own_money=True,
)

SAME_RECEIPT: Final = NoticeType(
    code="expenses.same_receipt",
    label="The same receipt is on two claims",
    variables=("number", "others"),
    audiences=("approver", "payer"),
    outside=(),
    channels=("screen", "email"),
    sample={"number": "C-1", "others": "CL-1 (paid)"},
)

PAID: Final = NoticeType(
    code="expenses.paid",
    label="Your claim or advance was paid",
    variables=("what", "number"),
    audiences=("payee",),
    outside=(),
    channels=("screen", "email"),
    sample={"what": "Your claim", "number": "CL-1"},
    own_money=True,
)

TAKEN_BACK: Final = NoticeType(
    code="expenses.claim_taken_back",
    label="Your approved claim was taken back",
    variables=("number", "reason"),
    audiences=("payee",),
    outside=(),
    channels=("screen", "email"),
    sample={"number": "CL-1", "reason": "Entered twice"},
    own_money=True,
)


def tell_taken_back(
    db: Session, tenant_id: UUID, claim: ExpenseClaim, reason: str
) -> None:
    try:
        with db.begin_nested():
            raise_notice(
                db,
                tenant_id,
                TAKEN_BACK,
                key=f"taken_back:{claim.id}",
                values={"number": claim.reference, "reason": reason[:500]},
                audiences={"payee": [claim.claimant_party_id]},
            )
    except Exception:  # the claim is taken back; its page says why
        logger.exception("expenses: a claimant could not be told")


EXPIRED: Final = NoticeType(
    code="expenses.claim_expired",
    label="Your claim was not decided in time",
    variables=("number", "days"),
    audiences=("payee",),
    outside=(),
    channels=("screen", "email"),
    sample={"number": "CL-1", "days": "30"},
    own_money=True,
)


def tell_expired(
    db: Session,
    tenant_id: UUID,
    person_id: UUID,
    number: str,
    days: int,
    key: str,
) -> None:
    try:
        with db.begin_nested():
            raise_notice(
                db,
                tenant_id,
                EXPIRED,
                key=f"claim_expired:{key}",
                values={"number": number, "days": str(days)},
                audiences={"payee": [person_id]},
            )
    except Exception:  # the claim is back all the same, and its history says so
        logger.exception("expenses: a claimant could not be told")


#: To who looks after what a leaver left.
LEAVERS_RETURNED: Final = NoticeType(
    code="expenses.leaver_returned",
    label="A claim or advance of somebody who has left came back",
    variables=("what", "number"),
    audiences=("keeper",),
    outside=(),
    channels=("screen", "email"),
    sample={"what": "Claim", "number": "CL-1"},
)

#: To the leaver, only at a private address they confirmed.
TO_LEAVER: Final = NoticeType(
    code="expenses.returned_to_leaver",
    label="What you handed in before leaving came back",
    variables=("what", "number"),
    audiences=("recipient",),
    outside=(),
    channels=("email",),
    needs_link=False,
    sample={"what": "Claim", "number": "CL-1"},
)

#: ``what`` -> (the record, whose it is, who looks after it, the recipient kind,
#: who may open it). Told: who holds both rights.
_LEFT: Final = {
    leaver_returns.CLAIM: (
        ExpenseClaim,
        "claimant_party_id",
        leaver_returns.KEEPER_RIGHT,
        "expense_claim_leaver",
        "expenses.claims.read",
    ),
    leaver_returns.ADVANCE: (
        CashAdvance,
        "person_party_id",
        ADVANCE_APPROVE_PERMISSION,
        "expense_advance_leaver",
        "expenses.advances.read",
    ),
}


def _private_of(what: str):  # type: ignore[no-untyped-def]
    model, owner, _right, _source, _read = _LEFT[what]

    def address(
        db: Session, tenant_id: UUID, record_id: UUID, slot: str, channel: str
    ) -> str | None:
        row = db.get(model, record_id)
        if row is None or row.tenant_id != tenant_id:
            return None
        person = getattr(row, owner)
        # after the last day the studio gives only an address they confirmed
        if not has_left(db, tenant_id, person):
            return None
        return reach_address(db, tenant_id, person, channel, proved_only=True)

    return address


def tell_leaver_returned(
    db: Session,
    tenant_id: UUID,
    what: str,
    person_id: UUID,
    record_id: UUID,
    number: str,
    key: str,
) -> None:
    _model, _owner, right, source, read = _LEFT[what]
    values = {"what": what.capitalize(), "number": number}
    try:
        with db.begin_nested():
            open_to = {
                row[0] for row in db.execute(current_staff(db, tenant_id, code=read))
            }
            keepers = [
                row[0]
                for row in db.execute(current_staff(db, tenant_id, code=right))
                if row[0] != person_id and row[0] in open_to
            ]
            raise_notice(
                db,
                tenant_id,
                LEAVERS_RETURNED,
                key=f"leaver_returned:{key}",
                values=values,
                audiences={"keeper": keepers},
            )
            raise_notice(
                db,
                tenant_id,
                TO_LEAVER,
                key=f"returned_to_leaver:{key}",
                values=values,
                addresses=((source, record_id, "private"),),
            )
    except Exception:  # it is back all the same, and its history says so
        logger.exception("expenses: a leaver's returned record could not be told")


def tell(
    db: Session,
    tenant_id: UUID,
    person_id: UUID,
    what: str,
    number: str,
    key: str,
) -> None:
    try:
        with db.begin_nested():
            raise_notice(
                db,
                tenant_id,
                PAID,
                key=f"paid:{key}",
                values={"what": what, "number": number},
                audiences={"payee": [person_id]},
            )
    except Exception:  # the payment stands; the record page says it was paid
        logger.exception("expenses: a payee could not be told")


def tell_private(db: Session, tenant_id: UUID, row: CashAdvance) -> None:
    amount = row.approved_amount or row.amount
    try:
        with db.begin_nested():
            raise_notice(
                db,
                tenant_id,
                PRIVATE,
                key=f"private:{row.id}",
                values={
                    "number": row.reference,
                    "amount": f"{row.currency_code} {amount:,.2f}",
                },
                audiences={"payee": [row.person_party_id]},
            )
    except Exception:  # the debt stands; it is on their advances
        logger.exception("expenses: a card holder could not be told")


def tell_paid_twice(db: Session, tenant_id: UUID, row: CashAdvance) -> None:
    amount = row.approved_amount or row.amount
    try:
        with db.begin_nested():
            raise_notice(
                db,
                tenant_id,
                PAID_TWICE,
                key=f"paid_twice:{row.id}:{row.payment_id}",
                values={
                    "number": row.reference,
                    "amount": f"{row.currency_code} {amount:,.2f}",
                },
                audiences={"payee": [row.person_party_id]},
            )
    except Exception:  # the debt stands; it is on their advances
        logger.exception("expenses: a person paid twice could not be told")


def tell_same_receipt(
    db: Session,
    row: ClaimReceived,
    claim: ExpenseClaim | None,
    others: list[SameReceipt],
    keys: list[str],
) -> bool:
    """Who approved either claim and who pays, by the numbers (D-1969). False
    where the notice failed."""
    tenant_id = row.tenant_id
    try:
        with db.begin_nested():
            approvers: set[UUID] = set()
            runs = [x.run_id for x in others]
            runs.append(None if claim is None else claim.approval_run_id)
            for run_id in runs:
                if run_id is not None:
                    approvers |= approved_by(db, tenant_id=tenant_id, run_id=run_id)
            payers = {x.id for x in holders(db, tenant_id, "expenses.payments.record")}
            claimant = row.claimant_party
            names = ", ".join(dict.fromkeys(f"{x.number} ({x.gone})" for x in others))
            told = sha256("|".join(sorted(keys)).encode()).hexdigest()[:24]
            raise_notice(
                db,
                tenant_id,
                SAME_RECEIPT,
                key=f"same_receipt:{row.id}:{told}",
                values={
                    "number": f"{row.number} from {row.application}",
                    "others": names,
                },
                audiences={
                    "approver": sorted(x for x in approvers if x != claimant),
                    "payer": sorted(x for x in payers - approvers if x != claimant),
                },
            )
    except Exception:  # the hold stands; it is on the received claim
        logger.exception("expenses: a same receipt could not be told")
        return False
    return True


def with_paid_notices(manifest: ModuleManifest) -> ModuleManifest:
    money.use_paid_notice(tell)
    cards.use_private_notice(tell_private)
    money.use_paid_twice_notice(tell_paid_twice)
    claim_received.use_same_receipt_notice(tell_same_receipt)
    claim_expiry.use_teller(tell_expired)
    leaver_returns.use_teller(tell_leaver_returned)
    money.use_taken_back_notice(tell_taken_back)
    return replace(
        manifest,
        dependencies=(*manifest.dependencies, "template_studio"),
        contributions=(
            *manifest.contributions,
            Contribution(NOTICE_POINT, PAID),
            Contribution(NOTICE_POINT, PRIVATE),
            Contribution(NOTICE_POINT, PAID_TWICE),
            Contribution(NOTICE_POINT, SAME_RECEIPT),
            *(
                Contribution(
                    MESSAGE_TEXTS_POINT,
                    MessageText(
                        SAME_RECEIPT.code,
                        "The same receipt: {number}",
                        "A receipt of claim {number} is also on {others}. What can "
                        "still be held here waits until this is settled. What is in "
                        "a bank file or with another application is asked back there.",
                        channel,
                    ),
                )
                for channel in SAME_RECEIPT.channels
            ),
            Contribution(NOTICE_POINT, EXPIRED),
            Contribution(NOTICE_POINT, LEAVERS_RETURNED),
            Contribution(NOTICE_POINT, TO_LEAVER),
            *(
                Contribution(
                    RECIPIENT_POINT,
                    RecipientSource(source, address=_private_of(what)),
                )
                for what, (_m, _o, _r, source, _read) in _LEFT.items()
            ),
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(
                    LEAVERS_RETURNED.code,
                    "{what} {number} of somebody who has left came back",
                    "{what} {number} is a draft again and its maker has left. "
                    "A claim can be handed in for them or cancelled. An advance "
                    "can only be cancelled, unless you asked for it yourself.",
                ),
            ),
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(
                    LEAVERS_RETURNED.code,
                    "{what} {number} came back",
                    "{what} {number} of somebody who has left is a draft again.",
                    "screen",
                ),
            ),
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(
                    TO_LEAVER.code,
                    "{what} {number} came back",
                    "{what} {number}, which you handed in before leaving, was not "
                    "decided and came back. The company has been asked to take it "
                    "up.",
                ),
            ),
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(
                    EXPIRED.code,
                    "Claim {number} came back to you",
                    "Claim {number} was not decided within {days} days. It is a "
                    "draft again under My records: hand it in again if it still "
                    "stands.",
                ),
            ),
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(
                    EXPIRED.code,
                    "Claim {number} came back to you",
                    "Claim {number} came back to you as a draft.",
                    "screen",
                ),
            ),
            Contribution(NOTICE_POINT, TAKEN_BACK),
            *(
                Contribution(
                    MESSAGE_TEXTS_POINT,
                    MessageText(
                        TAKEN_BACK.code,
                        "Claim {number} was taken back",
                        "The approval of your claim {number} was taken back: {reason}",
                        channel,
                    ),
                )
                for channel in TAKEN_BACK.channels
            ),
            *(
                Contribution(
                    MESSAGE_TEXTS_POINT,
                    MessageText(
                        PRIVATE.code,
                        "Card spending to pay back: {number}",
                        "{amount} of a company card's spending is private, to pay back "
                        "({number}).",
                        channel,
                    ),
                )
                for channel in PRIVATE.channels
            ),
            *(
                Contribution(
                    MESSAGE_TEXTS_POINT,
                    MessageText(
                        PAID_TWICE.code,
                        "Paid to you twice, to pay back: {number}",
                        "{amount} was paid to you above what was approved, to pay "
                        "back ({number}).",
                        channel,
                    ),
                )
                for channel in PAID_TWICE.channels
            ),
            *(
                Contribution(
                    MESSAGE_TEXTS_POINT,
                    MessageText(
                        PAID.code,
                        "{what} {number} was paid",
                        "{what} {number} was paid. It is under My records.",
                        channel,
                    ),
                )
                for channel in PAID.channels
            ),
        ),
    )


__all__ = [
    "EXPIRED",
    "LEAVERS_RETURNED",
    "PAID",
    "PAID_TWICE",
    "PRIVATE",
    "SAME_RECEIPT",
    "TAKEN_BACK",
    "TO_LEAVER",
    "tell",
    "tell_expired",
    "tell_leaver_returned",
    "tell_paid_twice",
    "tell_private",
    "tell_same_receipt",
    "tell_taken_back",
    "with_paid_notices",
]
