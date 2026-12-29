"""What must hold for assets: who approves, what an application without books
does, what a retired asset looks like, and when a count may finish."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_assets import actions
from dotmac_assets.models import AssetBook, AssetState, Vehicle
from dotmac_kernel.exceptions import BadRequestError


def _locked(book=None, vehicles=(), person=None):
    return SimpleNamespace(
        one=lambda model: book if model is AssetBook else None,
        all=lambda model: (
            vehicles
            if model is Vehicle
            else (book,)
            if model is AssetBook and book is not None
            else ()
        ),
        actor_id=str(person or uuid4()),
        tenant_id=uuid4(),
    )


@pytest.mark.parametrize("switched_on", [False, True])
def test_the_one_who_asked_is_stopped_only_when_the_setting_says_so(
    monkeypatch: pytest.MonkeyPatch, switched_on: bool
) -> None:
    maker = uuid4()
    monkeypatch.setattr(actions, "resolve", lambda db, spec, **_: switched_on)
    monkeypatch.setattr(actions, "_who", lambda locked: maker)
    spec = actions.SECOND_PERSON_DISPOSAL
    assert actions._same_person(None, _locked(), spec, maker) is switched_on
    assert actions._same_person(None, _locked(), spec, uuid4()) is False


def test_an_application_without_books_never_books(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(actions, "_without_books", True)
    said = actions._may_book(_locked(), SimpleNamespace())
    assert said == "This application keeps no books."


def _stood_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(actions, "_session", lambda row: None)
    monkeypatch.setattr(actions, "today", lambda db, tenant_id: date(2026, 12, 31))
    monkeypatch.setattr(actions, "written_off_states", lambda db, tenant_id: ())


def test_a_retired_asset_leaves_its_holder_its_books_and_the_road(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stood_in(monkeypatch)
    book = SimpleNamespace(status="active", written_through=None, book_kind_id=None)
    vehicle = SimpleNamespace(status="active")
    asset = SimpleNamespace(state=AssetState.IN_SERVICE, custodian_id=uuid4())
    row = SimpleNamespace(
        requested_on=date(2026, 3, 1),
        tenant_id=uuid4(),
        proceeds=0,
        selling_costs=0,
    )
    actions._retire(_locked(book, (vehicle,)), row, asset, date(2026, 3, 2))
    assert asset.state == AssetState.RETIRED and asset.custodian_id is None
    assert book.status == "derecognized"
    assert str(vehicle.status).endswith(("disposed", "DISPOSED"))
    assert row.prior_state == AssetState.IN_SERVICE.value


def test_an_asset_is_not_retired_before_it_was_asked() -> None:
    row = SimpleNamespace(requested_on=date(2026, 3, 1))
    with pytest.raises(BadRequestError):
        actions._retire(_locked(), row, SimpleNamespace(), date(2026, 2, 28))


def test_a_retired_disposal_is_not_cancelled() -> None:
    row = SimpleNamespace(disposed_on=date(2026, 3, 2))
    assert actions._may_cancel(_locked(), row) == "The asset is already retired."
