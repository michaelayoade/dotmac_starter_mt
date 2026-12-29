"""Generic CRUD manager utilities for service-layer boilerplate reduction.

Ported from dotmac_sub:app/services/crud.py (org infrastructure source of
truth). Tenancy scoping is NOT enforced by this class — it is enforced by
Postgres row-level security (RLS) policies on the underlying tables. Callers
must still go through a session that has the tenant context set (see
`dotmac_kernel.db.get_db`) for RLS to apply.

This class assumes UUID primary keys via the `uuid_pk()` convention, since
`_get_or_404` coerces entity IDs via `UUID(str(...))` before lookup.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Generic, TypeVar, cast
from uuid import UUID

from dotmac_kernel.exceptions import ConflictError, NotFoundError

logger = logging.getLogger(__name__)

TModel = TypeVar("TModel")


def _refuse_hard_delete(db: Any, entity: Any) -> None:
    from sqlalchemy import select

    from dotmac_kernel._in_use import STILL_USED, used_by
    from dotmac_kernel.write_rules import kept_because

    table = type(entity).__table__
    if why := kept_because(table):
        raise ConflictError(f"This record is never removed: {why}.", code="kept")
    # held until the delete, so nothing is added to it in between
    db.execute(select(table.c.id).where(table.c.id == entity.id).with_for_update())
    if used_by(db, getattr(entity, "tenant_id", None), {table: [entity.id]}):
        # nobody is named here, so nothing is named: one sentence for every reason
        raise ConflictError(STILL_USED, code="used")


class CRUDManager(Generic[TModel]):
    """Reusable CRUD primitives for services with model-only persistence logic."""

    model: type[TModel] | None = None
    not_found_detail: str = "Resource not found"
    soft_delete_field: str | None = None
    soft_delete_value = False

    @classmethod
    def _require_model(cls) -> type[TModel]:
        if cls.model is None:
            raise RuntimeError(f"{cls.__name__}.model must be set")
        return cls.model

    @classmethod
    def _payload_dict(cls, payload: Any, *, exclude_unset: bool) -> dict[str, Any]:
        if hasattr(payload, "model_dump"):
            dumped = payload.model_dump(exclude_unset=exclude_unset)
            return cast(dict[str, Any], dumped)
        if isinstance(payload, Mapping):
            return dict(payload)
        return dict(payload)

    @classmethod
    def _get_or_404(cls, db, entity_id: str | UUID, *, include_inactive: bool = False):
        try:
            uuid_id = UUID(str(entity_id))
        except ValueError:
            raise NotFoundError(cls.not_found_detail) from None
        model = cls._require_model()
        entity = db.get(model, uuid_id)
        if not entity:
            raise NotFoundError(cls.not_found_detail)
        # Treat soft-deleted rows as not found for get/update/delete,
        # unless the caller explicitly requests inactive rows (e.g. for
        # viewing newly-created ONTs that haven't been assigned yet).
        if cls.soft_delete_field and not include_inactive:
            try:
                if getattr(entity, cls.soft_delete_field) == cls.soft_delete_value:
                    raise NotFoundError(cls.not_found_detail)
            except AttributeError:
                # Misconfigured soft_delete_field; fall back to returning the entity.
                pass
        return entity

    @classmethod
    def create(cls, db, payload, *, commit: bool = True):
        """Create a new entity from the given payload.

        Args:
            db: Database session.
            payload: Data to create the entity with (Pydantic model or dict).
            commit: If True (default), commits the transaction.
                   If False, only flushes (caller controls transaction).

        Returns:
            The created entity.
        """
        model = cls._require_model()
        entity = model(**cls._payload_dict(payload, exclude_unset=False))
        db.add(entity)
        if commit:
            db.commit()
        else:
            db.flush()
        db.refresh(entity)
        return entity

    @classmethod
    def get(cls, db, entity_id: str):
        return cls._get_or_404(db, entity_id)

    @classmethod
    def get_including_inactive(cls, db, entity_id: str):
        """Like get(), but returns entities even if soft-deleted / inactive."""
        return cls._get_or_404(db, entity_id, include_inactive=True)

    @classmethod
    def update(cls, db, entity_id: str, payload, *, commit: bool = True):
        """Update an existing entity with the given payload.

        Args:
            db: Database session.
            entity_id: ID of the entity to update.
            payload: Data to update the entity with (Pydantic model or dict).
            commit: If True (default), commits the transaction.
                   If False, only flushes (caller controls transaction).

        Returns:
            The updated entity.

        Raises:
            NotFoundError: If entity not found.
        """
        entity = cls._get_or_404(db, entity_id)
        for key, value in cls._payload_dict(payload, exclude_unset=True).items():
            setattr(entity, key, value)
        if commit:
            db.commit()
        else:
            db.flush()
        db.refresh(entity)
        return entity

    @classmethod
    def delete(cls, db, entity_id: str, *, commit: bool = True):
        """Delete an entity (soft or hard delete based on configuration).

        A hard delete is refused for a record that is never removed, and while
        a row outside its one-to-one parts points at it: the database would
        otherwise remove or empty that row unasked.

        Args:
            db: Database session.
            entity_id: ID of the entity to delete.
            commit: If True (default), commits the transaction.
                   If False, only flushes (caller controls transaction).

        Raises:
            NotFoundError: If entity not found.
            ConflictError: If a hard delete is refused.
        """
        entity = cls._get_or_404(db, entity_id)
        if not cls.soft_delete_field:
            _refuse_hard_delete(db, entity)
        if cls.soft_delete_field:
            setattr(entity, cls.soft_delete_field, cls.soft_delete_value)
        else:
            db.delete(entity)
        if commit:
            db.commit()
        else:
            db.flush()


__all__ = [
    "CRUDManager",
]
