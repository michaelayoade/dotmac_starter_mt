"""The public forms open now, for whoever makes links to them."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select

from dotmac_forms.models import Form, FormOpening
from dotmac_forms.openings import OpeningStatus

__all__ = ["open_pages"]


def open_pages(db: Any, tenant_id: UUID) -> list[tuple[UUID, str, str, datetime]]:
    rows = db.execute(
        select(FormOpening.id, Form.name, FormOpening.created_at)
        .join(Form, Form.id == FormOpening.form_id)
        .where(
            FormOpening.tenant_id == tenant_id,
            Form.tenant_id == tenant_id,
            FormOpening.status == OpeningStatus.OPEN.value,
        )
        .order_by(Form.name)
    ).all()
    return [
        (row[0], f"the form {row[1]}", f"/public-form/{row[0]}", row[2]) for row in rows
    ]
