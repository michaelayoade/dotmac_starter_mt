"""The declared moves of contractor work, of devices that call in and of offered
projects: each is declared, and each function it names is there."""

from __future__ import annotations

from importlib import import_module
from operator import attrgetter

import dotmac_network_control.definitions  # noqa: F401  (declares the kind)
import pytest
from dotmac_kernel.doctype import kind_of
from dotmac_network_control.models import AcsCallIn
from dotmac_payables.invoice_records import InvoiceOffer, OfferState
from dotmac_payables.records import (
    ContractorWork,
    SupplierOffer,
    SupplierVisit,
    VisitStanding,
    WorkState,
)
from dotmac_projects.project_offers import OfferStanding, ProjectOffer


def _lifecycle(model):
    return kind_of(model.__table__).lifecycle


def test_contractor_work_moves() -> None:
    life = _lifecycle(ContractorWork)

    assert life.start == WorkState.APPROVED
    assert not life.actions
    assert {held: set(to) for held, to in life.moves} == {
        WorkState.APPROVED: {WorkState.ASKED_BACK, WorkState.ENDED},
        WorkState.ASKED_BACK: {WorkState.APPROVED, WorkState.ENDED},
        WorkState.ENDED: {WorkState.APPROVED},
    }


def test_an_ended_line_is_never_asked_back() -> None:
    moves = dict(_lifecycle(ContractorWork).moves)

    assert WorkState.ASKED_BACK not in moves[WorkState.ENDED]


def test_a_device_that_was_taken_in_does_not_move_again() -> None:
    life = _lifecycle(AcsCallIn)

    assert life.start == "unknown"
    assert "taken_in" not in dict(life.moves)


def test_an_offer_waits_again_only_by_the_end_of_its_match() -> None:
    life = _lifecycle(ProjectOffer)

    assert life.start == OfferStanding.WAITING
    assert set(dict(life.moves)[OfferStanding.WAITING]) == {
        OfferStanding.ACCEPTED,
        OfferStanding.CHANGED,
    }
    assert dict(life.movers)[OfferStanding.WAITING] == (
        "dotmac_projects.project_offers:undo",
    )


def test_an_offered_invoice_leaves_a_bill_only_to_wait_again() -> None:
    moves = dict(_lifecycle(InvoiceOffer).moves)

    assert moves[OfferState.ON_BILL] == (OfferState.WAITING,)
    assert moves[OfferState.ADVANCE] == (OfferState.WAITING,)


def test_a_visit_on_a_booked_bill_only_comes_off_to_be_looked_at() -> None:
    life = _lifecycle(SupplierVisit)

    assert life.start == VisitStanding.WAITING
    assert dict(life.moves)[VisitStanding.BILLED] == (VisitStanding.SET_ASIDE,)
    assert VisitStanding.DRAFTED not in dict(life.moves)[VisitStanding.NO_PAYEE]


@pytest.mark.parametrize(
    "model",
    [
        ContractorWork,
        AcsCallIn,
        ProjectOffer,
        SupplierOffer,
        InvoiceOffer,
        SupplierVisit,
    ],
)
def test_every_named_mover_is_there(model) -> None:
    for _, names in _lifecycle(model).movers:
        for name in names:
            module, _, function = name.partition(":")
            assert callable(attrgetter(function)(import_module(module)))
