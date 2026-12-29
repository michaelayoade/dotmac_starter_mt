"""A bought asset withdrawn, or given another price."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_assets import books
from dotmac_assets.contracts import AnotherPrice, AssetState, BoughtAsset


def _asset(**more: object) -> SimpleNamespace:
    return SimpleNamespace(
        **{
            "id": uuid4(),
            "code": "made",
            "state": AssetState.REGISTERED,
            "custodian_id": None,
            **more,
        }
    )


def _book(**more: object) -> SimpleNamespace:
    return SimpleNamespace(
        **{
            "start_on": None,
            "written_off": Decimal(0),
            "months_taken": 0,
            "reserve": 0,
            "impaired": 0,
            "prior_loss": 0,
            **more,
        }
    )


@pytest.mark.parametrize(
    "asset,book,stays",
    [
        ({}, {}, False),
        ({}, {"start_on": date(2030, 1, 1)}, True),
        ({}, {"written_off": Decimal(1)}, True),
        ({"custodian_id": uuid4()}, {}, True),
        ({"state": AssetState.IN_STORE}, {}, True),
    ],
)
def test_only_one_never_used_is_withdrawn(
    monkeypatch: pytest.MonkeyPatch, asset: dict, book: dict, stays: bool
) -> None:
    monkeypatch.setattr(books, "books_of", lambda *a: [_book(**book)])
    monkeypatch.setattr(books, "_open_work", lambda *a: None)
    assert bool(books._stays(None, uuid4(), _asset(**asset))) is stays  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("disposal", "maintenance", "said"),
    [(uuid4(), None, "open disposal"), (None, object(), "open maintenance")],
)
def test_one_with_open_work_is_not_withdrawn(
    monkeypatch: pytest.MonkeyPatch, disposal: object, maintenance: object, said: str
) -> None:
    monkeypatch.setattr(books, "books_of", lambda *a: [_book()])
    monkeypatch.setattr(books, "_open_maintenance", lambda *a: maintenance)
    db = SimpleNamespace(scalar=lambda query: disposal)

    why = books._stays(db, uuid4(), _asset())  # type: ignore[arg-type]

    assert why is not None and said in why


def test_a_correction_needs_a_name_and_an_amount() -> None:
    with pytest.raises(ValueError):
        books.correct_bought_cost(
            None,  # type: ignore[arg-type]
            tenant_id=uuid4(),
            bought_ref="line",
            difference=Decimal(0),
            correction_ref="bill",
            day=date(2030, 1, 1),
            actor_id=None,
        )


def test_the_cost_is_where_a_difference_goes_unless_said() -> None:
    assert AnotherPrice.COST.value == "cost"
    assert BoughtAsset.__dataclass_fields__["serial_number"].default is None
