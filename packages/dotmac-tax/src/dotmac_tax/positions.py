"""Fiscal positions: for one kind of partner, which tax and which account are
taken instead of the usual ones.

Tax holds which customer has which position (`treatments`) and asks
`FISCAL_POSITIONS` what to take. Nothing here chooses a position by itself. The
supplier's side and the account exchange are not asked by anybody yet.
"""

from __future__ import annotations

from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    Use,
    flag,
    kind,
    link,
    none,
    reference,
    removed_only,
    text,
    whole,
)
from dotmac_kernel.exceptions import ConflictError
from sqlalchemy import CheckConstraint, UniqueConstraint, select
from sqlalchemy.orm import Mapped, Session

from dotmac_tax.models import SCHEMA

_SHOWN = Use.LIST | Use.CREATE | Use.CHANGE


class FiscalPosition(Record):
    __tablename__ = "fiscal_positions"
    __kind__ = kind(
        "fiscal_position",
        "Fiscal position",
        from_file="Set up: it moves nothing.",
        no_own_fields="what tax and what account a kind of partner takes",
        read="tax.position.read",
        change="tax.position.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends="active",
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_fiscal_positions_name"),
        {"schema": SCHEMA},
    )

    name: Mapped[str] = text("Name", 200, uses=_SHOWN | Use.SEARCH)
    note: Mapped[str | None] = text("When it applies", 400, uses=_SHOWN)
    active: Mapped[bool] = flag("Active", True, uses=_SHOWN | Use.FILTER, switches=True)


class FiscalPositionMap(Record):
    """One exchange: a tax code for another or for none, or an account for
    another."""

    __tablename__ = "fiscal_position_maps"
    __kind__ = kind(
        "fiscal_position_map",
        "Exchange",
        no_own_fields="one tax or account taken instead of another",
        read="tax.position.read",
        change="tax.position.change",
        lifecycle=none("changed or removed"),
        sees=THROUGH_PARENT,
        parent="position_id",
        numbered=True,
        line="line_number",
        title="line_number",
        ends=removed_only("when its fiscal position is changed"),
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "position_id", "from_code_id", name="uq_fiscal_maps_code"
        ),
        UniqueConstraint(
            "tenant_id",
            "position_id",
            "from_account_id",
            name="uq_fiscal_maps_account",
        ),
        CheckConstraint(
            "(from_code_id IS NOT NULL AND from_account_id IS NULL "
            "AND to_account_id IS NULL AND (to_code_id IS NOT NULL) <> no_tax) "
            "OR (from_account_id IS NOT NULL AND from_code_id IS NULL "
            "AND to_code_id IS NULL AND NOT no_tax AND to_account_id IS NOT NULL)",
            name="ck_fiscal_position_maps_one",
        ),
        {"schema": SCHEMA},
    )

    position_id: Mapped[UUID] = link("fiscal_position", "Fiscal position", uses=_SHOWN)
    line_number: Mapped[int] = whole("Line", uses=Use.LIST)
    from_code_id: Mapped[UUID | None] = link("tax_code", "Tax", uses=_SHOWN)
    to_code_id: Mapped[UUID | None] = link("tax_code", "Take instead", uses=_SHOWN)
    no_tax: Mapped[bool] = flag("No tax", False, uses=_SHOWN)
    from_account_id: Mapped[UUID | None] = reference(
        "Account",
        why="an account of the books",
        of="accounting.account",
        uses=_SHOWN,
    )
    to_account_id: Mapped[UUID | None] = reference(
        "Take instead",
        why="an account of the books",
        of="accounting.account",
        uses=_SHOWN,
    )


class _Positions:
    """What a position changes. ``position_id`` None: nothing changes."""

    code = "tax"

    def choices(self, db: Session, tenant_id: UUID) -> list[tuple[UUID, str]]:
        rows = db.execute(
            select(FiscalPosition.id, FiscalPosition.name)
            .where(
                FiscalPosition.tenant_id == tenant_id,
                FiscalPosition.active.is_(True),
            )
            .order_by(FiscalPosition.name)
        )
        return [(row.id, row.name) for row in rows]

    def tax_code(
        self,
        db: Session,
        tenant_id: UUID,
        position_id: UUID | None,
        code_id: UUID,
    ) -> UUID | None:
        """The tax code to take. None: no tax, and only where it is ticked."""
        row = self._map(db, tenant_id, position_id, "from_code_id", code_id)
        if row is None:
            return code_id
        return None if row.no_tax else row.to_code_id

    def account(
        self,
        db: Session,
        tenant_id: UUID,
        position_id: UUID | None,
        account_id: UUID,
    ) -> UUID:
        row = self._map(db, tenant_id, position_id, "from_account_id", account_id)
        if row is None or row.to_account_id is None:
            return account_id
        return row.to_account_id

    def _map(
        self,
        db: Session,
        tenant_id: UUID,
        position_id: UUID | None,
        column: str,
        wanted: UUID,
    ) -> FiscalPositionMap | None:
        if position_id is None:
            return None
        active = db.scalar(
            select(FiscalPosition.active).where(
                FiscalPosition.tenant_id == tenant_id,
                FiscalPosition.id == position_id,
            )
        )
        if not active:  # gone or switched off: never the ordinary tax in silence
            raise ConflictError(
                "This fiscal position is not in use: choose another.", code="blocked"
            )
        return db.scalar(
            select(FiscalPositionMap)
            .where(
                FiscalPositionMap.tenant_id == tenant_id,
                FiscalPositionMap.position_id == position_id,
                getattr(FiscalPositionMap, column) == wanted,
            )
            .order_by(FiscalPositionMap.id)
            .limit(1)
        )


FISCAL_POSITIONS: Final = Partner("tax", _Positions())
