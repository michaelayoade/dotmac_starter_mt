"""Lead intake is one command and one declared list. New tests, unrun; the
command against a database is not covered here."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from dotmac_sales import public_intake
from dotmac_sales.intake import ALL_RESOURCES, ENQUIRY
from dotmac_sales.manifest import module


def test_enquiries_are_made_by_the_list_and_never_changed() -> None:
    assert ENQUIRY in ALL_RESOURCES
    assert "lead_enquiries" in module.tables


def test_the_people_of_leads_are_seen_through_leads() -> None:
    (opener,) = (
        entry.entry for entry in module.contributions if entry.point == "party.openers"
    )
    assert (opener.table, opener.read_right) == ("leads", "sales.lead.read")


def test_an_enquiry_has_its_create_form() -> None:
    assert [a.code for a in ENQUIRY.kind.declared.spec.actions] == ["create"]


def test_a_public_form_hands_in_as_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    said: dict[str, Any] = {}
    monkeypatch.setattr(
        public_intake, "set_audit_actor", lambda _db, **kw: said.update(kw)
    )
    monkeypatch.setattr(
        public_intake, "capture_enquiry", lambda _db, **kw: said.update(kw)
    )
    form, submission = uuid.uuid4(), uuid.uuid4()
    public_intake.LEAD_HAND_IN.take(
        None,  # type: ignore[arg-type]
        tenant_id=uuid.uuid4(),
        actor=form,
        submission_id=submission,
        form_name="Ask us",
        answers={"name": "Made Up", "email": "made.up@example.test"},
        consent="words " * 100,
        received_at=datetime.now(UTC),
    )
    assert said["actor_type"] == "system"
    assert said["consent_how"] == f"public-form:{submission}"
