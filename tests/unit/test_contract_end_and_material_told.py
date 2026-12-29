"""D-636: ending a contract shows what of ours the supplier still has, and
refuses nothing. D-638: the store hears a material request, who asked hears the
answer. Written new, not run."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_procurement import dues, notices
from dotmac_procurement.models import MaterialRelease, PurchaseOrder
from dotmac_procurement.releases import REFUSED_WHY

from app.example import buying


def test_every_source_adds_its_lines_and_none_is_none(monkeypatch) -> None:
    sources: list[object] = []
    monkeypatch.setattr(dues, "active_contributions", lambda point: sources)
    assert dues.still_out(None, uuid4(), uuid4(), bool) == []  # purchasing alone
    sources += [
        SimpleNamespace(permission="", owing=lambda db, t, s: ["Our stock: 1"]),
        SimpleNamespace(
            permission="money", without="Some", owing=lambda db, t, s: ["Advance: 2"]
        ),
    ]
    every = dues.still_out(None, uuid4(), uuid4(), lambda right: True)
    assert every == ["Our stock: 1", "Advance: 2"]
    without = dues.still_out(None, uuid4(), uuid4(), lambda right: False)
    assert without == ["Our stock: 1", "Some"]


def test_only_what_is_left_of_an_advance_is_said() -> None:
    def advance(number: str, paid: int, used: int) -> SimpleNamespace:
        return SimpleNamespace(
            number=number,
            currency_code="NGN",
            paid=Decimal(paid),
            used=Decimal(used),
            refunded=None,
        )

    db = SimpleNamespace(
        scalars=lambda query: [advance("A-1", 500, 500), advance("A-2", 500, 100)]
    )
    assert buying._advances_left(db, uuid4(), uuid4()) == [
        "Advance A-2 not used up: NGN 400.00"
    ]


def test_stock_of_the_contractor_and_of_its_people(monkeypatch) -> None:
    supplier, person = uuid4(), uuid4()  # the vendor person's record
    db = SimpleNamespace(scalars=lambda query: SimpleNamespace(all=lambda: [person]))
    monkeypatch.setattr(
        buying, "held", lambda db, tenant, holder, by: [f"{holder}:{by}"]
    )
    assert buying._contractor_stock(db, uuid4(), supplier) == [
        f"Our stock: installer:{person}"
    ]


@pytest.fixture
def told(monkeypatch) -> list[dict]:
    said: list[dict] = []
    monkeypatch.setattr(
        notices,
        "raise_notice",
        stand_in(
            notices.raise_notice,
            lambda db, tenant, notice, **more: said.append(
                {"code": notice.code, **more}
            ),
        ),
    )
    return said


@pytest.mark.parametrize(
    ("code", "why", "answer"),
    [
        ("release", "", "released: 200 m"),
        ("refuse", "None in store", "refused: None in store"),
    ],
)
def test_who_asked_hears_the_answer(told, code: str, why: str, answer: str) -> None:
    row = SimpleNamespace(
        id=uuid4(),
        order_id=uuid4(),
        asked_by_id=uuid4(),
        what="cable",
        released="200 m" if code == "release" else None,
    )
    db = SimpleNamespace(
        get=lambda model, key: row if model is MaterialRelease else None,
        info={REFUSED_WHY: {row.id: why}},
    )
    ctx = SimpleNamespace(db=db, tenant_id=uuid4())
    notices._tell(ctx, MaterialRelease, code, row.id, None)
    assert told[0]["audiences"] == {"asker": [row.asked_by_id]}
    assert told[0]["values"]["answer"] == answer


def test_the_store_hears_of_a_request(told, monkeypatch) -> None:
    keeper = uuid4()
    order = SimpleNamespace(id=uuid4(), order_number="PO-1")
    asked = SimpleNamespace(id=uuid4(), what="cable")
    db = SimpleNamespace(
        scalars=lambda query: SimpleNamespace(first=lambda: asked),
        get=lambda model, key: order,
    )
    monkeypatch.setattr(
        notices, "holders", lambda db, tenant, right: [SimpleNamespace(id=keeper)]
    )
    ctx = SimpleNamespace(db=db, tenant_id=uuid4())
    notices._tell(ctx, PurchaseOrder, "ask_release", order.id, None)
    assert told[0]["code"] == notices.ASKED_FOR_MATERIAL.code
    assert told[0]["audiences"] == {"store": [keeper]}
