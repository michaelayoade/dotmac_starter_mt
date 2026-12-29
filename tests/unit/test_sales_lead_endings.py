"""How each record of the lead journey ends. New tests, unrun."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import dotmac_sales.intake  # noqa: F401  (declares the records)
import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.write_rules import kept_because
from dotmac_sales import definitions
from dotmac_sales.models import (
    LeadEnquiry,
    LeadFieldMatch,
    LeadFormAnswer,
    LeadSource,
    Pipeline,
)


@pytest.mark.parametrize("model", [LeadEnquiry, LeadFormAnswer, LeadFieldMatch])
def test_what_came_in_is_never_removed(model: type) -> None:
    why = kept_because(model.__table__)
    assert why and not why.startswith("ended by")


@pytest.mark.parametrize(
    ("model", "field"), [(LeadSource, "ends_on"), (Pipeline, "is_active")]
)
def test_a_list_entry_is_ended_by_its_field(model: type, field: str) -> None:
    assert kept_because(model.__table__) == f"ended by {field}"


@pytest.mark.parametrize("on", [True, False])
def test_nothing_enters_a_pipeline_that_is_off(
    monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    stage = SimpleNamespace(pipeline_id=uuid4())
    pipeline = SimpleNamespace(is_active=on)
    monkeypatch.setattr(
        definitions,
        "_own",
        lambda _ctx, model, _key: pipeline if model is Pipeline else stage,
    )
    if on:
        definitions._stage_entered(None, uuid4())  # type: ignore[arg-type]
    else:
        with pytest.raises(ActionRefused):
            definitions._stage_entered(None, uuid4())  # type: ignore[arg-type]
