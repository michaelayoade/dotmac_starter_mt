""" "Installation finished": a reason, nothing still expected, what follows shown
first, today only."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_kernel.lists import FieldErrors
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_services import pages, ports
from dotmac_subscriptions import charges

_T = UUID(int=1)
_S = UUID(int=2)
_NOW = datetime(2026, 12, 27, 10, tzinfo=UTC)


def _service(installed: datetime | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        id=_S, subscription_id=UUID(int=3), installed_at=installed, status="ORDERED"
    )


def _setup(
    monkeypatch: pytest.MonkeyPatch, row: SimpleNamespace, expected: list[str]
) -> SimpleNamespace:
    asked: list[list[str]] = []

    def work(_db: object, _tenant: object, refs: list[str]) -> list[str]:
        asked.append(refs)
        return expected

    monkeypatch.setattr(ports, "expected_work", work)
    monkeypatch.setattr(ports, "start_says", lambda *a: ("Billed from today.",))
    monkeypatch.setattr(pages, "get_service", lambda *a, **k: row)
    monkeypatch.setattr(pages, "company_day", lambda _db, _t, at: at.date())
    return SimpleNamespace(db=None, tenant_id=_T, asked=asked)


def test_what_follows_is_shown_first(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _setup(monkeypatch, _service(), [])
    said = [row[0] for row in pages._installation_follows(ctx, str(_S), {}).rows]
    assert said == [
        "Recorded as installed today.",
        "Billed from today.",
        "This cannot be taken back.",
    ]
    assert ctx.asked == [[str(_S), str(UUID(int=3))]]


def test_a_recorded_day_stands(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _setup(monkeypatch, _service(_NOW - timedelta(days=2)), [])
    said = [row[0] for row in pages._installation_follows(ctx, str(_S), {}).rows]
    assert said[0] == "Installation is already recorded on 25 Dec 2026; it stands."


def test_what_is_still_expected_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _setup(monkeypatch, _service(), ["visit 'Install' (scheduled)"])
    with pytest.raises(FieldErrors) as refused:
        pages._installation_follows(ctx, str(_S), {})
    assert refused.value.errors["why"].params == {
        "what": "visit 'Install' (scheduled)"
    }


def test_without_a_reason_nothing_happens() -> None:
    with pytest.raises(FieldErrors):
        pages._installed(SimpleNamespace(), _S, {"why": "  "})


def _contract(**more: object) -> SimpleNamespace:
    said = {
        "id": _S,
        "tenant_id": _T,
        "status": "waiting",
        "billing_account_id": UUID(int=4),
        "count_rule": "works",
        "setup_price": None,
    }
    return SimpleNamespace(**{**said, **more})


@pytest.mark.parametrize(
    "more", [{"status": "active"}, {"count_rule": None}, {"billing_account_id": None}]
)
def test_a_plan_not_started_by_installation(more: dict[str, object]) -> None:
    assert charges.installed_start(None, _contract(**more), _NOW) is None


@pytest.mark.parametrize(
    ("needs_period", "paid_from", "found"),
    [
        (True, None, ("postpaid", _NOW)),
        (False, None, ("unpaid", _NOW)),
        (False, _NOW - timedelta(days=3), ("prepaid", _NOW)),
        (False, _NOW + timedelta(days=3), ("prepaid", _NOW + timedelta(days=3))),
    ],
)
def test_paid_time_counts_from_the_later_of_installed_and_paid(
    monkeypatch: pytest.MonkeyPatch,
    needs_period: bool,
    paid_from: datetime | None,
    found: tuple[str, datetime],
) -> None:
    state = (
        None
        if paid_from is None
        else SimpleNamespace(starts_at=paid_from, ends_at=paid_from)
    )
    monkeypatch.setattr(charges, "needs_period", stand_in(charges.needs_period, lambda *a: needs_period))
    monkeypatch.setattr(charges, "_charged_lines", stand_in(charges._charged_lines, lambda *a: [UUID(int=5)]))
    monkeypatch.setattr(charges, "_asked", stand_in(charges._asked, lambda *a: [object()]))
    monkeypatch.setattr(charges, "line_state", stand_in(charges.line_state, lambda *a: state))
    monkeypatch.setattr(charges, "_never_came_in", lambda _s: False)
    monkeypatch.setattr(charges, "_voided_unanswered", lambda _s: False)
    assert charges.installed_start(None, _contract(), _NOW) == found
