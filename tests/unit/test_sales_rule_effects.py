"""A rule gives only a lead nobody has, and plans one follow-up at a time."""

from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_sales import rule_effects


@pytest.mark.parametrize(("owner", "given"), [(None, 1), (UUID(int=7), 0)])
def test_a_rule_never_takes_a_lead_from_somebody(
    monkeypatch: pytest.MonkeyPatch, owner: UUID | None, given: int
) -> None:
    done: list[object] = []
    monkeypatch.setattr(rule_effects, "_give", lambda *a: done.append(a))
    lead = SimpleNamespace(id=UUID(int=2), owner_id=owner)
    ctx = SimpleNamespace(
        tenant_id=UUID(int=1), db=SimpleNamespace(scalar=lambda _q: lead)
    )
    about = SimpleNamespace(kind="lead", record_id=lead.id)
    rule_effects._give_lead(ctx, about, {"person": str(UUID(int=3))}, "k")
    assert len(done) == given


@pytest.mark.parametrize(
    ("confirmed", "others", "lately", "opened"),
    [
        (True, False, 0, 1),
        (True, True, 0, 0),
        (False, False, 0, 0),
        (True, False, 20, 0),
    ],
)
def test_a_rule_leaves_what_it_cannot_tell_to_a_person(
    monkeypatch: pytest.MonkeyPatch,
    confirmed: bool,
    others: bool,
    lately: int,
    opened: int,
) -> None:
    done: list[object] = []
    monkeypatch.setattr(rule_effects, "_make_customer", lambda *a: done.append(a))
    monkeypatch.setattr(rule_effects, "_confirmed", lambda *a: confirmed)
    monkeypatch.setattr(rule_effects, "_reached_elsewhere", lambda *a: others)
    monkeypatch.setattr(rule_effects, "_opened_lately", lambda *a: lately)
    monkeypatch.setattr(rule_effects, "resolve", lambda *a, **k: 20)
    monkeypatch.setattr(rule_effects, "write_audit_event", lambda *a, **k: None)
    lead = SimpleNamespace(id=UUID(int=2), party_id=UUID(int=4))
    db = SimpleNamespace(scalar=lambda _q: lead)
    ctx = SimpleNamespace(tenant_id=UUID(int=1), db=db, can=lambda _r: True)
    about = SimpleNamespace(kind="lead", record_id=lead.id)
    rule_effects._accept_customer(ctx, about, {}, "k")
    assert len(done) == opened
