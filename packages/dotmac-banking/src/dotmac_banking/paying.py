"""What another module hands the bank when something is ready to be paid.

A module that owes money contributes one `PaymentSource` at the point
``banking.payment_sources``; banking reads it when it makes a file and again
for every line. The bank keeps who has been paid: one source, once, over all
files and payments by hand.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any, NamedTuple
from uuid import UUID

from dotmac_kernel.commands import Command, Key
from dotmac_kernel.money import Money
from sqlalchemy.orm import Session

PAYMENT_SOURCES = "banking.payment_sources"


class Paid(NamedTuple):
    """A command of the source for banking to run with the line, and what it
    books after its status."""

    command: Command
    value: Any
    then: Callable[[], None] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ReadyToPayV1:
    """One payment, as it stands now."""

    source_kind: str  # "payables.supplier_payment", "expenses.claim_liability"
    source_id: UUID  # paid once; a part payment is a source of its own
    payee_ref: str  # "supplier:<id>", "employee:<id>"
    payee_name: str
    bank_code: str
    #: The source's own row and its sealed column. The number is opened by
    #: banking when it makes the line, and never travels as text.
    account_row: Any = field(repr=False)
    account_column: str
    #: Where the name check of that number is kept, as
    #: (record_type, record_id, field) of `dotmac_integration.checks.Subject`.
    check_subject: tuple[str, str, str]
    amount: Money  # what leaves the bank, after tax withheld
    #: The company account the source proposes. Whoever makes the file chooses.
    proposed_account_id: UUID | None = None
    reference: str  # at most 35 characters; goes on the bank line
    due_on: date


@dataclass(frozen=True, slots=True, kw_only=True)
class PaidByBankV1:
    """The bank paid a line."""

    source_id: UUID
    day: date
    reference: str
    #: The company account the file paid from, and its ledger account if named.
    bank_account_id: UUID
    cash_account_ref: str | None
    #: For the source's own command; derived from the line, so paying again after
    #: a reversal is a new request.
    key: Key


@dataclass(frozen=True, slots=True)
class NotReadyV1:
    """It exists and may not be paid now."""

    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class PaymentSource:
    source_kind: str
    #: Needed beside the bank file's own right to see and pay these.
    right: str
    #: Ids of what is approved and unpaid.
    waiting: Callable[[Session, UUID], Sequence[UUID]]
    #: As it is now. NotReadyV1: not approved, voided, or the account changed
    #: since the approval. None: there is no such item.
    read: Callable[[Session, UUID, UUID], ReadyToPayV1 | NotReadyV1 | None]
    #: The bank confirmed the line: the source records its payment, in the
    #: same save. It may write through its own open road, and returns the
    #: commands of its own (`Paid`) that banking then runs with keys derived from
    #: ``done.key``, all after locking together; None when it has none.
    paid: Callable[[Any, PaidByBankV1], Sequence[Paid] | None]
    #: The right that sees names and single amounts of these lines ("": who
    #: reads bank payments sees them). See `dotmac_banking.private_lines`.
    private_lines: str = ""
    #: The bank paid a whole file: all this source's lines at once, one day and
    #: one reference, so it can book one entry. Without it ``paid`` is called
    #: line by line.
    paid_together: (
        Callable[[Any, Sequence[PaidByBankV1]], Sequence[Paid] | None] | None
    ) = None
    #: What the source locks before Banking takes its own lock of an item, where
    #: the source's own presses lock that first and then ask where the payment
    #: stands. Asked with every id the bank confirms in one save.
    lock_first: Callable[[Session, UUID, Sequence[UUID]], None] | None = None


__all__ = [
    "PAYMENT_SOURCES",
    "NotReadyV1",
    "Paid",
    "PaidByBankV1",
    "PaymentSource",
    "ReadyToPayV1",
]
