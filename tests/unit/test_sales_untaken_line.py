"""An agreed line nobody took: its owner is told, once per line, staff only."""

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_sales import handover, messages

_T = UUID(int=1)


@pytest.mark.parametrize(
    ("said", "why"),
    [
        ("Not taken: No VAT category", "No VAT category"),
        (handover.NOT_TAKEN, ""),
        ("Billed with the subscription", ""),
        ("", ""),
    ],
    ids=["left", "not-heard-yet", "taken", "with-the-order"],
)
def test_only_a_line_left_with_a_reason(
    monkeypatch: pytest.MonkeyPatch, said: str, why: str
) -> None:
    monkeypatch.setattr(handover, "billed_said", lambda *a: said)
    assert handover.why_untaken(None, _T, None) == why  # type: ignore[arg-type]


@pytest.mark.parametrize("owner", [UUID(int=2), None], ids=["owner", "nobody"])
def test_the_owner_is_told_else_who_changes_orders(
    monkeypatch: pytest.MonkeyPatch, owner: UUID | None
) -> None:
    raised: list[dict[str, object]] = []
    monkeypatch.setattr(
        messages,
        "raise_notice",
        stand_in(messages.raise_notice, lambda *a, **k: raised.append(k)),
    )
    monkeypatch.setattr(
        messages,
        "get_rule",
        stand_in(messages.get_rule, lambda *a: SimpleNamespace(roles=())),
    )
    monkeypatch.setattr(
        messages, "roles_with", stand_in(messages.roles_with, lambda *a: ("sales",))
    )
    db = SimpleNamespace(get=lambda *a: SimpleNamespace(owner_id=owner))
    order = SimpleNamespace(id=UUID(int=3), lead_id=UUID(int=4), number="SO-1")
    line = SimpleNamespace(id=UUID(int=5), description="Home 50")
    messages.line_not_taken(db, _T, order, line, "No VAT category.")
    assert raised[0]["key"] == f"sales.line_not_taken:{line.id}"
    assert raised[0]["audiences"] == {"owner": () if owner is None else (owner,)}
    assert raised[0]["roles"] == (() if owner else ("sales",))
    assert raised[0]["values"] == {
        "number": "SO-1",
        "line": "Home 50",
        "reason": "No VAT category",
    }


@pytest.mark.parametrize(
    ("agreed", "heard", "told"),
    [(20, 0, 1), (20, 20, 0), (20, None, 0), (1, None, 1)],
    ids=["sold-late", "old", "old-nobody-says", "agreed-lately"],
)
def test_the_days_count_from_the_later_of_agreement_and_sale(
    monkeypatch: pytest.MonkeyPatch, agreed: int, heard: int | None, told: int
) -> None:
    now = datetime.now(UTC)
    line = SimpleNamespace(id=UUID(int=5), status="open")
    quote = SimpleNamespace(accepted_at=now - timedelta(days=agreed))
    order = SimpleNamespace(id=UUID(int=3), quote=quote, lines=[line])
    day = None if heard is None else now - timedelta(days=heard)
    monkeypatch.setattr(messages, "resolve", lambda *a, **k: 7)
    monkeypatch.setattr(messages, "why_untaken", lambda *a: "No VAT category")
    monkeypatch.setattr(messages, "heard_on", lambda *a: day)
    monkeypatch.setattr(
        messages, "line_not_taken", stand_in(messages.line_not_taken, lambda *a: None)
    )
    db = SimpleNamespace(
        scalars=lambda _q: SimpleNamespace(all=lambda: [order.id]),
        scalar=lambda _q: order,
    )
    sessions = SimpleNamespace(transaction=lambda: nullcontext(db))
    done = messages.tell_untaken(sessions, object(), SimpleNamespace(tenant_id=_T))
    assert done.counters == {"untaken": told}
