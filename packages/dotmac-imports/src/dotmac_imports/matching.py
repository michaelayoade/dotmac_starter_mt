"""How a set of headings was matched, remembered per kind for the next file."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_imports.contracts import normalize_column
from dotmac_imports.models import ImportMatching


@dataclass(frozen=True, slots=True)
class Remembered:
    mapping: tuple[tuple[str, str], ...]
    heading_row: int
    formats: dict[str, str] | None


def headings_key(headings: Sequence[str]) -> str:
    said = json.dumps([normalize_column(heading) for heading in headings])
    return hashlib.sha256(said.encode()).hexdigest()


def _found(
    db: Session, tenant_id: UUID, kind: str, headings: Sequence[str]
) -> ImportMatching | None:
    return db.scalar(
        select(ImportMatching).where(
            ImportMatching.tenant_id == tenant_id,
            ImportMatching.kind == kind,
            ImportMatching.headings_sha256 == headings_key(headings),
        )
    )


def recall(
    db: Session, tenant_id: UUID, kind: str, headings: Sequence[str]
) -> Remembered | None:
    row = _found(db, tenant_id, kind, headings)
    if row is None:
        return None
    return Remembered(
        tuple((target, source) for target, source in row.column_mapping),
        row.heading_row,
        row.formats,
    )


def remember(
    db: Session,
    tenant_id: UUID,
    kind: str,
    headings: Sequence[str],
    *,
    mapping: Sequence[tuple[str, str]],
    heading_row: int,
    formats: dict[str, str] | None,
    by: str,
) -> None:
    row = _found(db, tenant_id, kind, headings)
    if row is None:
        row = ImportMatching(
            tenant_id=tenant_id, kind=kind, headings_sha256=headings_key(headings)
        )
        db.add(row)
    row.column_mapping = [list(pair) for pair in mapping]
    row.heading_row = heading_row
    row.formats = formats
    row.updated_by = by
    db.flush()


__all__ = ["Remembered", "headings_key", "recall", "remember"]
