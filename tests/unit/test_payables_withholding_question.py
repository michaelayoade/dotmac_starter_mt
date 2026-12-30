"""D-2164: whether the company withholds tax from its suppliers is a question.
Until it is answered none is paid, and a payment approved under another answer
does not leave."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_payables import withholding
from dotmac_payables.contracts import InvalidAmount, WithholdingDecision
from dotmac_payables.with_tax import TaxMissing

TENANT, PLACE = uuid4(), uuid4()


def _says(monkeypatch, answer: str, place: str = "", *, tax: bool = True) -> None:
    said = {withholding.ANSWER.key: answer, withholding.JURISDICTION.key: place}
    monkeypatch.setattr(withholding, "resolve", lambda db, spec, **_: said[spec.key])

    def runs() -> object:
        if not tax:
            raise TaxMissing
        return object()

    monkeypatch.setattr(withholding, "supplier_tax", runs)


def test_nobody_has_answered_at_the_start() -> None:
    assert withholding.ANSWER.default == "not_said"


@pytest.mark.parametrize(
    ("answer", "place", "tax", "names"),
    [
        ("not_said", str(PLACE), True, "The company withholds tax from suppliers"),
        ("yes", "", True, "The authority tax is withheld for"),
        ("yes", "Lagos", True, "The authority tax is withheld for"),
        ("yes", str(PLACE), False, "needs Tax"),
    ],
)
def test_what_is_missing_is_named(
    monkeypatch, answer: str, place: str, tax: bool, names: str
) -> None:
    _says(monkeypatch, answer, place, tax=tax)
    with pytest.raises(ConflictError, match=names):
        withholding.answered(None, TENANT)


def test_no_needs_neither_tax_nor_an_authority(monkeypatch) -> None:
    _says(monkeypatch, "no", tax=False)
    assert withholding.answered(None, TENANT) == withholding.Answered(None)


def _approved(answer: str | None, authority: UUID | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        tenant_id=TENANT, withholding_answer=answer, withholding_authority=authority
    )


@pytest.mark.parametrize(
    ("now", "place", "payment", "stops"),
    [
        ("no", "", _approved("no"), ""),
        ("yes", str(PLACE), _approved("yes", PLACE), ""),
        ("yes", str(PLACE), _approved("no"), "cancel it and prepare it again"),
        ("no", "", _approved("yes", PLACE), "cancel it and prepare it again"),
        ("yes", str(PLACE), _approved("yes", uuid4()), "prepare it again"),
        ("no", "", _approved(None), "prepare it again"),
        ("not_said", "", _approved("no"), "first, yes or no"),
    ],
)
def test_a_payment_leaves_under_the_answer_it_was_approved_with(
    monkeypatch, now: str, place: str, payment: SimpleNamespace, stops: str
) -> None:
    _says(monkeypatch, now, place)
    why = withholding.why_not_as_approved(None, payment)
    assert why == "" if not stops else stops in why


def test_a_decision_is_whole() -> None:
    assert WithholdingDecision("no").payload() == {
        "answer": "no",
        "authority": None,
        "base": None,
    }
    with pytest.raises(InvalidAmount, match="names its authority"):
        WithholdingDecision("yes", PLACE).payload()
