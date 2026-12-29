"""A button whose answer and command lock a row, on PostgreSQL (D-1496).

Shown, changed by somebody else, pressed: the new answer is shown and nothing is
saved. Pressed with that one: saved. Run against a filled database:
``TEST_DATABASE_URL`` (the app login) and ``PREVIEW_TENANT_ID``.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session


def test_a_locking_answer_is_shown_and_confirmed() -> None:
    url = os.getenv("TEST_DATABASE_URL")
    tenant = os.getenv("PREVIEW_TENANT_ID")
    if not url or not tenant:
        pytest.skip("run preview/run.sh: TEST_DATABASE_URL, PREVIEW_TENANT_ID")
    from dotmac_kernel.action_preview import (
        PreviewAsked,
        asking,
        calculated,
        confirm_worked,
    )
    from dotmac_kernel.lists import ListContext, Worked
    from dotmac_kernel.models import Party
    from dotmac_kernel.web_surfaces import STAFF

    import app.example.main  # noqa: F401  (the key the seal is made with)

    tenant_id = uuid.UUID(tenant)
    engine = sa.create_engine(url)
    scope = sa.text("SELECT set_config('app.current_tenant', :t, true)")

    def locked(db: Session, party_id: uuid.UUID) -> Any:
        return db.scalar(sa.select(Party).where(Party.id == party_id).with_for_update())

    def rename(party_id: uuid.UUID, name: str) -> None:
        with Session(engine) as other:
            other.execute(scope, {"t": tenant})
            locked(other, party_id).display_name = name
            other.commit()

    def press(party_id: uuid.UUID, seal: str, saved: list[str]) -> None:
        def works(ctx: Any, record_id: str, values: Any) -> Worked:
            return Worked(("Name",), ((locked(ctx.db, party_id).display_name,),))

        with Session(engine) as db:
            db.execute(scope, {"t": tenant})
            ctx = ListContext(
                db,
                tenant_id,
                None,
                "seal-check",
                datetime.now(UTC),
                audience=STAFF,
            )
            with asking(seal), calculated(ctx, "seen", str(party_id), {}, works):
                row = locked(db, party_id)  # the command's own lock comes first
                confirm_worked()
                saved.append(row.display_name)

    with Session(engine) as db:
        db.execute(scope, {"t": tenant})
        party_id, name = db.execute(
            sa.select(Party.id, Party.display_name).limit(1)
        ).one()
    saved: list[str] = []
    try:
        with pytest.raises(PreviewAsked) as shown:
            press(party_id, "", saved)
        rename(party_id, "Changed in between")
        with pytest.raises(PreviewAsked) as again:
            press(party_id, shown.value.preview.seal, saved)
        assert again.value.differs
        assert again.value.preview.worked.rows == (("Changed in between",),)
        assert saved == []
        press(party_id, again.value.preview.seal, saved)
        assert saved == ["Changed in between"]
    finally:
        rename(party_id, name)
