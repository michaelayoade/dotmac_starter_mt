"""Every previewed action, previewed twice on filled data: the same seal.

A seal that differs between two looks at the same record means the person is
shown the preview again and again and the action is never done. Run against a
filled database: ``TEST_DATABASE_URL`` (the app login) and
``PREVIEW_TENANT_ID``. An action with no record it can be previewed on is named
in the skip, so it is not taken for checked.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

#: Answers for the questions an action cannot be run without, by
#: ``(model name, action code)``. Filled as phase 13 finds them.
ANSWERS: dict[tuple[str, str], dict[str, Any]] = {}
#: Records tried per action before it counts as not covered.
TRIED = 25


def test_every_previewed_action_seals_the_same_twice() -> None:
    url = os.getenv("TEST_DATABASE_URL")
    tenant = os.getenv("PREVIEW_TENANT_ID")
    if not url or not tenant:
        pytest.skip("run preview/run.sh: TEST_DATABASE_URL, PREVIEW_TENANT_ID")
    from dotmac_kernel.action_preview import (
        PreviewAsked,
        PreviewRefused,
        asking,
        run_shown,
    )
    from dotmac_kernel.audit_record import as_signed_in
    from dotmac_kernel.commands import Key
    from dotmac_kernel.doctype import kind_of
    from dotmac_kernel.exceptions import DomainError
    from dotmac_kernel.list_action import FieldErrors
    from dotmac_kernel.lists import ListContext, RecordChanged
    from dotmac_kernel.models import Party
    from dotmac_kernel.record_actions import previewed_actions
    from dotmac_kernel.signed_in import SignedInPerson
    from dotmac_kernel.web_surfaces import STAFF

    import app.example.main  # noqa: F401  (composes every module's actions)

    tenant_id = uuid.UUID(tenant)
    engine = sa.create_engine(url)
    scope = sa.text("SELECT set_config('app.current_tenant', :t, true)")
    differing: list[str] = []
    refused: list[str] = []
    not_covered: list[str] = []
    for model, code, _asks, _books in previewed_actions():
        kind = kind_of(model.__table__)
        assert kind is not None
        named = f"{kind.code}.{code}"
        action = next(a for a in kind.lifecycle.actions if a.code == code)
        with Session(engine) as db:
            db.execute(scope, {"t": tenant})
            person = db.scalar(sa.select(Party.id).limit(1))
            column = getattr(model, kind.lifecycle.column)
            records = db.scalars(
                sa.select(model.id)
                .where(model.tenant_id == tenant_id, column.in_(action.from_states))
                .limit(TRIED)
            ).all()
            signed = SignedInPerson(
                id=person,
                tenant_id=tenant_id,
                display_name="Seal check",
                email=None,
                audience=STAFF,
                permissions=frozenset(),
                all_permissions=True,
            )
            seen = False
            for record_id in records:
                seals = []
                for _ in range(2):
                    db.rollback()
                    db.execute(scope, {"t": tenant})
                    as_signed_in(db, signed)
                    ctx = ListContext(
                        db=db,
                        tenant_id=tenant_id,
                        actor=signed,
                        actor_id=str(person),
                        now=datetime.now(UTC),
                        permissions=frozenset(),
                        audience=STAFF,
                    )
                    try:
                        with asking(""):
                            run_shown(
                                ctx,
                                model,
                                code,
                                record_id,
                                key=Key("form", uuid.uuid4().hex),
                                reason="seal check",
                                day=datetime.now(UTC).date(),
                                values=ANSWERS.get((model.__name__, code), {}),
                            )
                    except PreviewAsked as shown:
                        seals.append(shown.preview.seal)
                    except PreviewRefused:
                        refused.append(named)
                        break
                    except (DomainError, FieldErrors, RecordChanged):
                        break  # this record can't take it; try another
                if len(seals) == 2:
                    seen = True
                    if seals[0] != seals[1]:
                        differing.append(named)
                    break
            db.rollback()
        if not seen:
            not_covered.append(named)
    assert not differing, f"the seal differs between two previews: {differing}"
    assert not refused, f"the preview refuses: {sorted(set(refused))}"
    if not_covered:
        pytest.skip(f"no record to preview for: {', '.join(sorted(not_covered))}")
