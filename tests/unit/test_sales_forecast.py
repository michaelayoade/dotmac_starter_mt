"""What open leads are expected to bring. New tests from the rules, unrun; the
figures against a database are not covered here."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from dotmac_sales import definitions, forecast
from dotmac_sales.forecast import EXPECTATION_REPORT


def test_the_figure_is_never_added_across_currencies() -> None:
    assert "currency" in EXPECTATION_REPORT.shape.group_by


@pytest.mark.parametrize(
    ("own", "taken"),
    [(None, 60), (20, 60), (35, None)],
    ids=["none yet", "the old stage's", "a person's own"],
)
def test_a_lead_takes_the_new_stage_s_chance_unless_it_has_its_own(
    monkeypatch: pytest.MonkeyPatch, own: int | None, taken: int | None
) -> None:
    old, new = uuid4(), uuid4()
    stages = {old: 20, new: 60}
    monkeypatch.setattr(
        definitions,
        "_own",
        lambda _ctx, _model, key: SimpleNamespace(default_probability=stages[key]),
    )
    held = {"stage_id": new}
    definitions._takes_chance(
        None,  # type: ignore[arg-type]
        held,
        SimpleNamespace(stage_id=old, probability=own),  # type: ignore[arg-type]
    )
    assert held.get("probability") == taken


def test_the_owner_filter_offers_only_owners_of_rows_the_reader_sees(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One question, over the keys of the reader's own rows."""
    seen = uuid4()
    asked: list[Any] = []
    keys = sa.select(sa.literal(1))
    reader = SimpleNamespace(
        filtered_query=lambda _scope, query: asked.append(query.viewer) or keys
    )
    monkeypatch.setattr(forecast, "EXPECTATION", SimpleNamespace(reader=reader))
    statements: list[str] = []

    def execute(statement: Any) -> list[tuple[Any, str]]:
        statements.append(str(statement))
        return [(seen, "Made Up")]

    ctx = SimpleNamespace(
        db=SimpleNamespace(execute=execute),
        tenant_id=uuid4(),
        actor_id=str(uuid4()),
        audience="staff",
        can=lambda _right: True,
    )
    assert forecast._owners(ctx) == ((str(seen), "Made Up"),)  # type: ignore[arg-type]
    assert len(asked) == len(statements) == 1 and "owner_id" in statements[0]
    ctx.can = lambda _right: False
    assert forecast._owners(ctx) == ()  # type: ignore[arg-type]
