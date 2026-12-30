"""Which documents the books hold through their opening balances only."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.models import BookingOrderSent
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_accounting.models import OpeningWord


def left_to_opening(
    db: Session, tenant_id: UUID, owner: str, document_id: UUID
) -> bool:
    """These books hold the document through the opening balance only: "Book what
    was kept" marked it so, or a person's newest word says it."""
    mark = BookingOrderSent
    if (
        db.scalar(
            select(mark.id).where(
                mark.tenant_id == tenant_id,
                mark.owner == owner,
                mark.order_id == document_id,
                mark.part == "odoc",
            )
        )
        is not None
    ):
        return True
    return said_in_opening(db, tenant_id, owner, document_id) is not None


def newest_word(
    db: Session, tenant_id: UUID, owner: str, document_id: UUID
) -> OpeningWord | None:
    return db.scalar(
        select(OpeningWord)
        .where(
            OpeningWord.tenant_id == tenant_id,
            OpeningWord.owner == owner,
            OpeningWord.document_id == str(document_id),
        )
        .order_by(OpeningWord.number.desc())
        .limit(1)
    )


def said_in_opening(
    db: Session, tenant_id: UUID, owner: str, document_id: UUID
) -> OpeningWord | None:
    """The word that stands, None where none was said or it was taken back."""
    word = newest_word(db, tenant_id, owner, document_id)
    return word if word is not None and word.word == "said" else None


__all__ = ["left_to_opening", "newest_word", "said_in_opening"]
