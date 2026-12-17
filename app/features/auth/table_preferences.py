"""Bounded, user-owned table presentation preferences.

The stored keys are opaque presentation choices. They never become SQL column
names or grant access to data; each list owner still chooses its query and
renders only authorized columns. The browser intersects saved keys with that
page's current approved field catalog so removed columns disappear safely.
"""

from __future__ import annotations

import re
from uuid import UUID

from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.models import Party
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.features.auth.models import TableColumnPreference

_KEY = re.compile(r"^[a-z0-9][a-z0-9_-]{0,119}$")
_MAX_COLUMNS = 128
_MAX_TABLES_PER_PARTY = 64


def _validate_table_key(table_key: str) -> None:
    if not _KEY.fullmatch(table_key):
        raise BadRequestError("Invalid table key")


def _validate_columns(visible_columns: list[str]) -> list[str]:
    if (
        not isinstance(visible_columns, list)
        or not 1 <= len(visible_columns) <= _MAX_COLUMNS
        or any(
            not isinstance(key, str) or not _KEY.fullmatch(key)
            for key in visible_columns
        )
        or len(set(visible_columns)) != len(visible_columns)
    ):
        raise BadRequestError("Invalid visible columns")
    return visible_columns


def read_selection(
    db: Session, *, tenant_id: UUID, party_id: UUID, table_key: str
) -> list[str] | None:
    _validate_table_key(table_key)
    row = db.scalar(
        select(TableColumnPreference).where(
            TableColumnPreference.tenant_id == tenant_id,
            TableColumnPreference.party_id == party_id,
            TableColumnPreference.table_key == table_key,
        )
    )
    return list(row.visible_columns) if row is not None else None


def write_selection(
    db: Session,
    *,
    tenant_id: UUID,
    party_id: UUID,
    table_key: str,
    visible_columns: list[str],
) -> list[str]:
    _validate_table_key(table_key)
    columns = _validate_columns(visible_columns)
    # Serialize this party's writes so simultaneous new keys cannot both
    # pass the per-party row limit. Existing keys remain editable at the cap.
    owner = db.scalar(
        select(Party.id)
        .where(Party.tenant_id == tenant_id, Party.id == party_id)
        .with_for_update()
    )
    if owner is None:
        raise BadRequestError("Unknown preference owner")
    row = db.scalar(
        select(TableColumnPreference).where(
            TableColumnPreference.tenant_id == tenant_id,
            TableColumnPreference.party_id == party_id,
            TableColumnPreference.table_key == table_key,
        )
    )
    if row is None:
        count = db.scalar(
            select(func.count(TableColumnPreference.id)).where(
                TableColumnPreference.tenant_id == tenant_id,
                TableColumnPreference.party_id == party_id,
            )
        )
        if count is None:
            raise RuntimeError("Preference count query returned no row")
        if count >= _MAX_TABLES_PER_PARTY:
            raise BadRequestError("Too many saved tables")
        try:
            with conflict_savepoint(db):
                db.add(
                    TableColumnPreference(
                        tenant_id=tenant_id,
                        party_id=party_id,
                        table_key=table_key,
                        visible_columns=columns,
                    )
                )
                db.flush()
        except IntegrityError:
            # Another tab may have created the same user's first row between
            # the read and insert. Retry as an update without losing the
            # request transaction or its tenant context.
            row = db.scalar(
                select(TableColumnPreference).where(
                    TableColumnPreference.tenant_id == tenant_id,
                    TableColumnPreference.party_id == party_id,
                    TableColumnPreference.table_key == table_key,
                )
            )
            if row is None:
                raise
            row.visible_columns = columns
    else:
        row.visible_columns = columns
    db.flush()
    return list(columns)


__all__ = ["read_selection", "write_selection"]
