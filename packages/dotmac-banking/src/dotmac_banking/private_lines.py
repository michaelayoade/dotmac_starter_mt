"""Payments whose names and single amounts only their source's own right sees.

A `PaymentSource` that names ``private_lines`` (salaries, say) has its lines in
no list, export or API of banking: who reads bank files sees one total per file.
Their names and amounts are on the file's private page, which asks that right,
and so does every command on them. A statement line that carries such a
payment's reference or payee is left out of banking's lists the same way.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.lists import ListContext
from dotmac_kernel.records import Entry, EntryLink
from sqlalchemy import String, and_, cast, exists, func, or_, select, true

from dotmac_banking.models import (
    AccountConfirmation,
    BankAccount,
    BankFile,
    BankFileLine,
    BankStatement,
    BankStatementLine,
    CashAccountObservation,
    MatchAllocation,
    MatchDecision,
)
from dotmac_banking.paying import PAYMENT_SOURCES

#: Held by no role until an administrator gives it by name. A list cannot ask a
#: source's own right, so private payment lines are read on their file's page;
#: the statement lines of a private account are read with this right.
NO_LIST: Final = "banking.bank_payment.all_private"


#: The history line written each time private lines are shown.
PRIVATE_READ: Final = "banking.private_lines.read"


def private_rights() -> dict[str, str]:
    """By source kind, the right that sees its names and amounts."""
    found: Any = active_contributions(PAYMENT_SOURCES)
    return {s.source_kind: s.private_lines for s in found if s.private_lines}


def line_filter(viewer: Viewer) -> Any:
    kinds = sorted(private_rights())
    return BankFileLine.source_kind.not_in(kinds) if kinds else true()


def confirmation_filter(viewer: Viewer) -> Any:
    """A confirmed account names a payee and a bank: one of a private source is
    seen only with that source's right."""
    hidden = sorted(
        k for k, right in private_rights().items() if not viewer.holds(right)
    )
    return AccountConfirmation.source_kind.not_in(hidden) if hidden else true()


def carries_private(kinds: Sequence[str]) -> Any:
    """Whether a statement line shows one of these payments."""
    return exists(
        select(BankFileLine.id).where(
            BankFileLine.tenant_id == BankStatementLine.tenant_id,
            BankFileLine.source_kind.in_(kinds),
            or_(
                and_(
                    BankFileLine.reference != "",
                    or_(
                        BankStatementLine.reference.contains(BankFileLine.reference),
                        BankStatementLine.description.contains(BankFileLine.reference),
                    ),
                ),
                func.lower(BankStatementLine.counterparty)
                == func.lower(BankFileLine.payee_name),
            ),
        )
    ).correlate(BankStatementLine)


def matched_noted(kinds: Sequence[str]) -> Any:
    """Whether a standing match ties a statement line to a private note."""
    return exists(
        select(MatchDecision.id)
        .join(MatchAllocation, MatchAllocation.decision_id == MatchDecision.id)
        .join(
            CashAccountObservation,
            CashAccountObservation.id == MatchAllocation.observation_id,
        )
        .where(
            MatchDecision.tenant_id == BankStatementLine.tenant_id,
            MatchDecision.statement_line_id == BankStatementLine.id,
            MatchDecision.reversed_at.is_(None),
            or_(
                *(
                    CashAccountObservation.source_ref.startswith(f"private:{kind}:")
                    for kind in kinds
                )
            ),
        )
    ).correlate(BankStatementLine)


def observation_filter(viewer: Viewer) -> Any:
    return CashAccountObservation.source_ref.not_like("private:%")


def matched_private(kinds: Sequence[str]) -> Any:
    """Whether a standing match ties a statement line to one of these payments:
    the matched entry carries the payment's reference or its id."""
    bare = func.replace(cast(BankFileLine.source_id, String), "-", "")
    return exists(
        select(BankFileLine.id)
        .select_from(MatchDecision)
        .join(MatchAllocation, MatchAllocation.decision_id == MatchDecision.id)
        .join(
            CashAccountObservation,
            CashAccountObservation.id == MatchAllocation.observation_id,
        )
        .join(
            BankFileLine,
            and_(
                BankFileLine.tenant_id == CashAccountObservation.tenant_id,
                BankFileLine.source_kind.in_(kinds),
                or_(
                    and_(
                        BankFileLine.reference != "",
                        CashAccountObservation.reference == BankFileLine.reference,
                    ),
                    func.replace(CashAccountObservation.source_ref, "-", "").contains(
                        bare
                    ),
                ),
            ),
        )
        .where(
            MatchDecision.tenant_id == BankStatementLine.tenant_id,
            MatchDecision.statement_line_id == BankStatementLine.id,
            MatchDecision.reversed_at.is_(None),
        )
    ).correlate(BankStatementLine)


def on_private_account() -> Any:
    return exists(
        select(BankAccount.id)
        .join(BankStatement, BankStatement.account_id == BankAccount.id)
        .where(
            BankStatement.tenant_id == BankStatementLine.tenant_id,
            BankStatement.id == BankStatementLine.statement_id,
            BankAccount.is_private.is_(True),
        )
    ).correlate(BankStatementLine)


def statement_filter(viewer: Viewer) -> Any:
    kinds = sorted(private_rights())
    found = [~on_private_account()]
    if kinds:
        found += [
            ~carries_private(kinds),
            ~matched_private(kinds),
            ~matched_noted(kinds),
        ]
    return and_(*found)


def private_right_of(ctx: ListContext, statement_line_id: UUID) -> list[str]:
    """The rights a statement line asks, beyond banking's own."""

    def holds(condition: Any) -> bool:
        return bool(
            ctx.db.scalar(
                select(BankStatementLine.id).where(
                    BankStatementLine.tenant_id == ctx.tenant_id,
                    BankStatementLine.id == statement_line_id,
                    condition,
                )
            )
        )

    found = {
        right
        for kind, right in private_rights().items()
        if holds(
            or_(
                carries_private([kind]),
                matched_private([kind]),
                matched_noted([kind]),
            )
        )
    }
    if holds(on_private_account()):
        found.add(NO_LIST)
    return sorted(found)


def private_words(count: int, total: Any, currency: str) -> str:
    """What stands for lines a reader may not see. One line's total would be its
    amount, so it has no figure."""
    if count == 1:
        return "1 private line; totals and balances include private lines"
    return f"{count} private lines, total {total} {currency}"


def private_totals(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    """One total per private source in the file, without names."""
    kinds = private_rights()
    # the lines are as they were when the file was made
    made_at = ctx.db.scalar(
        select(BankFile.made_at).where(
            BankFile.tenant_id == ctx.tenant_id, BankFile.id == UUID(record_id)
        )
    )
    rows = ctx.db.execute(
        select(
            BankFileLine.source_kind,
            BankFileLine.currency_code,
            func.count(),
            func.sum(BankFileLine.amount),
        )
        .where(
            BankFileLine.tenant_id == ctx.tenant_id,
            BankFileLine.file_id == UUID(record_id),
            BankFileLine.source_kind.in_(sorted(kinds)),
            BankFileLine.status != "left_out",
        )
        .group_by(BankFileLine.source_kind, BankFileLine.currency_code)
        .order_by(BankFileLine.source_kind)
    ).all()
    found = [
        Entry(
            kind,
            made_at,
            "",
            private_words(count, total, currency),
            link=EntryLink(
                route="banking:files:private_lines",
                params={"file_id": record_id, "kind": kind},
                read="banking.bank_file.read",
            ),
        )
        for kind, currency, count, total in rows
    ]
    return found[offset : offset + limit]


__all__ = [
    "NO_LIST",
    "PRIVATE_READ",
    "line_filter",
    "private_right_of",
    "private_rights",
    "private_totals",
    "private_words",
    "statement_filter",
]
