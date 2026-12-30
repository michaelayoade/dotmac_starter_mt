# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""A check is stored without its number and is not checked without a provider."""

from __future__ import annotations

import uuid

import pytest
from dotmac_integration import checks
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.test_integration_isolation import migrated_scratch  # noqa: F401
from tests.test_integration_organisation_pg import (  # noqa: F401
    _audit_wiring,
    app,
    keys,
    organisations,
)

_CAPABILITY = "conformance.check.v1"
_SUBJECT = checks.Subject("made_up", "1", "account_number")


def _ask(db, tenant_id, person):
    return checks.ask(
        db,
        tenant_id=tenant_id,
        capability_id=_CAPABILITY,
        subject=_SUBJECT,
        number="0000000001",
        asked_by=person,
    )


def test_with_no_provider_the_answer_is_not_checked_and_no_number_is_kept(
    app, organisations
):
    mine, other = organisations
    with app(mine) as db:
        _ask(db, mine, uuid.uuid4())
        db.commit()
    with app(mine) as db:
        found = checks.check_of(
            db,
            tenant_id=mine,
            capability_id=_CAPABILITY,
            subject=_SUBJECT,
            number="0000000001",
        )
        assert (found.status, found.code) == (checks.NOT_CHECKED, "no_provider")
        assert found.sealed_value is None and found.last_four == "0001"
        row = db.execute(text("SELECT * FROM mod_intg.tenant_value_checks")).one()
        assert "0000000001" not in str(row)
        assert (
            checks.check_of(
                db,
                tenant_id=mine,
                capability_id=_CAPABILITY,
                subject=_SUBJECT,
                number="0000000002",
            )
            is None
        )
    with app(other) as db:
        assert not db.execute(
            text("SELECT id FROM mod_intg.tenant_value_checks")
        ).all()
    with app(mine) as db, pytest.raises(DBAPIError, match="permission"):
        db.execute(text("DELETE FROM mod_intg.tenant_value_checks"))


def test_a_person_is_limited_per_hour(app, organisations, monkeypatch):
    mine, _ = organisations
    person = uuid.uuid4()
    monkeypatch.setattr(checks, "resolve", lambda *a, **k: 1)
    with app(mine) as db:
        _ask(db, mine, person)
        with pytest.raises(checks.CheckRefused):
            _ask(db, mine, person)


def test_nothing_is_asked_of_every_record_unless_the_setting_is_on(app, organisations):
    mine, _ = organisations
    with app(mine) as db:
        assert checks.check_everything(db, mine) == 0
