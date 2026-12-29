"""One merchant account per provider in one installation (D-2061).

A connection speaks for the account only when somebody has said so: the
provider's first connection by itself, every other one, and every new key
inside one (its mark changes), by a person. The question is kept per
connection and mark; every answer is added to and none is changed. Payments
knows nothing of the connections themselves: the side that asks the provider
hands in the mark and whether this is the first.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from sqlalchemy import exists, select, text
from sqlalchemy.orm import Session, aliased

from dotmac_payments.contracts import Conflict
from dotmac_payments.models import ProviderAccount, ProviderAccountAnswer

SAME: Final = "same"
ANOTHER: Final = "another"
_FIRST_WHY: Final = "The provider's first payment connection."


def _hold(db: Session, scope: TenantScope, provider: str) -> None:
    """The first connection and every answer take their turn per provider."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"payments.account:{scope.tenant_id}:{provider}"},
        )


def _question(
    db: Session, scope: TenantScope, provider: str, connection_id: UUID, mark: str
) -> ProviderAccount | None:
    return db.scalar(
        select(ProviderAccount).where(
            ProviderAccount.tenant_id == scope.tenant_id,
            ProviderAccount.provider_type == provider,
            ProviderAccount.connection_id == connection_id,
            ProviderAccount.account_mark == mark,
        )
    )


def _answered(db: Session, scope: TenantScope, provider: str) -> UUID | None:
    """A question of this provider that somebody, or the first use, answered."""
    return db.scalar(
        select(ProviderAccount.id)
        .where(
            ProviderAccount.tenant_id == scope.tenant_id,
            ProviderAccount.provider_type == provider,
            ProviderAccount.answer.is_not(None),
        )
        .limit(1)
    )


def _say(db: Session, row: ProviderAccount, answer: str, actor: str, why: str) -> None:
    now = datetime.now(UTC)
    row.answer, row.answered_at, row.answered_by = answer, now, actor
    db.add(
        ProviderAccountAnswer(
            tenant_id=row.tenant_id,
            account_id=row.id,
            answer=answer,
            answered_at=now,
            answered_by=actor,
            why=why,
        )
    )
    db.flush()


def account_answer(
    db: Session,
    *,
    scope: TenantScope,
    provider: str,
    connection_id: UUID,
    mark: str,
    first: bool,
    name: str = "",
    keep: bool = True,
) -> str:
    """What was answered for this connection with these keys: "same",
    "another" or "" (not answered). The first time it is seen the question is
    kept. ``first``: it is the provider's one connection that takes payments;
    it is the account by itself while nothing was answered for the provider.
    ``keep=False``: the same answer by reading only, nothing kept or held."""
    provider = provider.strip().upper()
    row = _question(db, scope, provider, connection_id, mark)
    if row is None and not keep:
        return SAME if first and _answered(db, scope, provider) is None else ""
    if row is None:
        _hold(db, scope, provider)
        row = _question(db, scope, provider, connection_id, mark)
    if row is None:
        answered = _answered(db, scope, provider)
        row = ProviderAccount(
            tenant_id=scope.tenant_id,
            provider_type=provider,
            connection_id=connection_id,
            connection_name=(name or provider)[:200],
            account_mark=mark,
            seen_at=datetime.now(UTC),
        )
        db.add(row)
        db.flush()
        if first and answered is None:
            _say(db, row, SAME, "system", _FIRST_WHY)
    return row.answer or ""


def answer_account(
    db: Session,
    *,
    scope: TenantScope,
    account_id: UUID,
    answer: str,
    actor: str,
    why: str,
) -> None:
    """A person's answer, or the correction of an earlier one. The caller checks
    the right and commits."""
    if answer not in (SAME, ANOTHER) or not why.strip():
        raise Conflict("an answer is same or another, and says why")
    asked = select(ProviderAccount).where(
        ProviderAccount.tenant_id == scope.tenant_id,
        ProviderAccount.id == account_id,
    )
    row = db.scalar(asked)
    if row is None:
        raise Conflict("no such connection question")
    _hold(db, scope, row.provider_type)
    row = db.scalar(asked.with_for_update().execution_options(populate_existing=True))
    assert row is not None
    if row.answer == answer:
        raise Conflict("this is answered so already")
    _say(db, row, answer, actor, why.strip())


def account_connections(db: Session, scope: TenantScope, provider: str) -> set[UUID]:
    """The connections that were ever said to be the provider's account: what
    was kept under their names stays theirs."""
    return set(
        db.scalars(
            select(ProviderAccount.connection_id)
            .join(
                ProviderAccountAnswer,
                (ProviderAccountAnswer.tenant_id == ProviderAccount.tenant_id)
                & (ProviderAccountAnswer.account_id == ProviderAccount.id),
            )
            .where(
                ProviderAccount.tenant_id == scope.tenant_id,
                ProviderAccount.provider_type == provider.strip().upper(),
                ProviderAccountAnswer.answer == SAME,
            )
        )
    )


def one_account(
    db: Session, scope: TenantScope, provider: str, connection_id: UUID
) -> set[UUID]:
    """The connections whose names mean the same money as this one's."""
    theirs = account_connections(db, scope, provider)
    return theirs if connection_id in theirs else {connection_id}


def account_question_open(db: Session, *, scope: TenantScope, provider: str) -> bool:
    """Whether a connection of this provider still waits for its answer, asked
    of its newest keys: ones replaced before anybody answered block nothing."""
    later = aliased(ProviderAccount)
    return (
        db.scalar(
            select(ProviderAccount.id)
            .where(
                ProviderAccount.tenant_id == scope.tenant_id,
                ProviderAccount.provider_type == provider.strip().upper(),
                ProviderAccount.answer.is_(None),
                ~exists().where(
                    later.tenant_id == ProviderAccount.tenant_id,
                    later.provider_type == ProviderAccount.provider_type,
                    later.connection_id == ProviderAccount.connection_id,
                    later.seen_at > ProviderAccount.seen_at,
                ),
            )
            .limit(1)
        )
        is not None
    )
