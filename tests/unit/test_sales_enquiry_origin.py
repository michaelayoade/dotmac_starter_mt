"""Where an enquiry came from is kept as it came (not run)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_sales import intake


def test_the_code_stays_when_no_campaign_answers() -> None:
    kept = intake._origin_columns(None, uuid4(), intake.Origin(" SPRING ", "a-1"))
    assert kept == {
        "campaign_code": "SPRING",
        "campaign_id": None,
        "advert_ref": "a-1",
        "page_ref": None,
    }


def test_the_campaign_that_answers_is_linked(monkeypatch: pytest.MonkeyPatch) -> None:
    found = uuid4()
    asked = SimpleNamespace(target=lambda db, tenant, code: found)
    monkeypatch.setattr(
        intake,
        "active_contributions",
        lambda point: (asked,) if point == intake.LINK_CAMPAIGN_POINT else (),
    )
    kept = intake._origin_columns(None, uuid4(), intake.Origin("SPRING"))
    assert kept["campaign_id"] == found


def test_what_happens_by_itself_counts_for_nobody() -> None:
    from datetime import UTC, datetime

    from dotmac_sales import moments

    added: list[object] = []
    db = SimpleNamespace(add=added.append, flush=lambda: None)
    moments.note(
        db,
        tenant_id=uuid4(),
        lead_id=uuid4(),
        moment=moments.GIVEN,
        at=datetime.now(UTC),
        by_id=None,
    )
    assert added[0].by_id is None and added[0].moment == "given"
