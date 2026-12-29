"""VAT of a credit note after earlier ones, on lines at different rates.
A: 100 and 7.50 VAT. B: 100 without VAT."""

from decimal import Decimal as D
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import money_back
from dotmac_billing.money_back import by_treatment, carried_after, tax_of
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in


class _Note:
    def __init__(self, **said):
        self.__dict__.update(said)


class TaxSnapshot:
    def __init__(self, treatment_code, basis, tax):
        self.treatment_code = treatment_code
        self.taxable_basis = Money.of(basis, currency("NGN"))
        self.tax_amount = Money.of(tax, currency("NGN"))


def _replace(old, **said):
    new = _Note(**old.__dict__)
    if isinstance(old, TaxSnapshot):
        new.treatment_code = old.treatment_code
    new.__dict__.update(said)
    return new


_LINES = {"a": (D("107.50"), D("7.50")), "b": (D("100.00"), D("0.00"))}


def _left(*notes):
    return carried_after(_LINES, list(notes), 2)


def test_the_untaxed_line_credited_then_part_of_the_rest() -> None:
    left = _left(("1", False, D("100.00"), D("0.00"), {"b"}))
    assert tax_of(left, D("53.75"), set(), 2) == D("3.75")


def test_the_taxed_line_credited_then_part_of_the_rest() -> None:
    left = _left(("1", False, D("107.50"), D("7.50"), {"a"}))
    assert tax_of(left, D("50.00"), set(), 2) == D("0.00")


def test_a_whole_credit_first_then_a_line() -> None:
    left = _left(("1", False, D("107.50"), D("3.89"), set()))
    assert tax_of(left, D("100.00"), {"a"}, 2) == D("3.61")


def test_a_voided_note_gives_its_part_back() -> None:
    left = _left(
        ("1", False, D("107.50"), D("7.50"), {"a"}),
        ("1", True, D("107.50"), D("7.50"), {"a"}),
    )
    assert left == _LINES


def test_two_taxed_rates_each_by_its_own_lines_rows() -> None:
    """A: 100 and 7.50 at one rate, B: 100 and 5.00 at another. A credited, then
    52.50 on the whole: all of its VAT is B's."""
    lines = {"a": (D("107.50"), D("7.50")), "b": (D("105.00"), D("5.00"))}
    left = carried_after(lines, [("1", False, D("107.50"), D("7.50"), {"a"})], 2)
    assert tax_of(left, D("52.50"), set(), 2) == D("2.50")
    rows = {"a": [("high", D("7.50"))], "b": [("low", D("5.00"))]}
    assert by_treatment({"b": D("2.50")}, rows) == {"low": D("2.50")}


def test_a_part_of_the_untaxed_line_is_no_rates_basis(monkeypatch) -> None:
    """The taxed line credited first: a later part comes from the untaxed one."""
    left = _left(("1", False, D("107.50"), D("7.50"), {"a"}))
    monkeypatch.setattr(
        money_back, "_credited", stand_in(money_back._credited, lambda *a: (True,))
    )
    monkeypatch.setattr(
        money_back, "_carried", stand_in(money_back._carried, lambda *a: left)
    )
    lines = [SimpleNamespace(id=key, obligation_id=key) for key in ("a", "b")]
    row = SimpleNamespace(
        treatment_code="std", tax_amount=D("7.50"), taxable_basis=D("100.00")
    )
    found = iter([lines, [row], []])
    db = SimpleNamespace(
        execute=lambda statement: SimpleNamespace(scalars=lambda: next(found))
    )
    invoice = SimpleNamespace(id=uuid4(), minor_units=2, obligation_id=None)
    split = money_back._later_split(db, TenantScope(uuid4()), invoice, D("50.00"), None)
    assert split is not None
    assert not any(split[0].values()) and not any(split[1].values())


def test_a_first_credit_over_both_lines_names_only_the_taxed_part(monkeypatch) -> None:
    """103.75 of 207.50: VAT 3.75, on 50 of the taxed line, not on 100."""
    monkeypatch.setattr(
        money_back, "_carried", stand_in(money_back._carried, lambda *a: _left())
    )
    lines = [SimpleNamespace(id=key, obligation_id=key) for key in ("a", "b")]
    row = SimpleNamespace(
        treatment_code="std", tax_amount=D("7.50"), taxable_basis=D("100.00")
    )
    found = iter([lines, [row], []])
    db = SimpleNamespace(
        execute=lambda statement: SimpleNamespace(scalars=lambda: next(found))
    )
    invoice = SimpleNamespace(id=uuid4(), minor_units=2, obligation_id=None)
    split = money_back._later_split(
        db, TenantScope(uuid4()), invoice, D("103.75"), None
    )
    assert split == ({"std": D("3.75")}, {"std": D("50.00")})


@pytest.mark.parametrize(
    ("codes", "expected"),
    [
        (("std",), {"std": "50.00"}),
        (("std", "levy"), {"std": "50.00", "levy": "50.00"}),  # not half each
    ],
)
def test_the_credit_note_states_the_splits_own_basis(
    monkeypatch, codes, expected
) -> None:
    """D-762: 103.75 of 207.50 is taxable 50.00 on the note, not 100.00."""
    basis = {code: D("50.00") for code in codes}
    vat = {code: D("3.75") / len(codes) for code in codes}
    assert (
        money_back._basis_by_treatment(
            {"a": D("50.00"), "b": D("50.00")},
            {"a": [(code, D("100.00")) for code in codes]},
        )
        == {key: D(value) for key, value in expected.items()}
        == basis
    )
    taxes = tuple(
        TaxSnapshot(code, D("100.00"), D("7.50") / len(codes)) for code in codes
    )
    monkeypatch.setattr(
        money_back,
        "_document_financial_snapshots",
        stand_in(
            money_back._document_financial_snapshots, lambda *a, **k: (taxes, None)
        ),
    )
    monkeypatch.setattr(
        money_back,
        "_later_split",
        stand_in(money_back._later_split, lambda *a: (vat, basis)),
    )
    monkeypatch.setattr(
        money_back, "_credit_of", stand_in(money_back._credit_of, lambda *a: _Note())
    )
    monkeypatch.setattr(money_back, "replace", _replace)
    invoice = SimpleNamespace(id=uuid4(), minor_units=2, currency="NGN")
    amounts = SimpleNamespace(
        total=Money.of(D("103.75"), currency("NGN")),
        pre_tax=Money.of(D("100.00"), currency("NGN")),
        tax=Money.of(D("3.75") * 1, currency("NGN")),
    )
    note = money_back._copied_credit(
        None,
        TenantScope(uuid4()),
        invoice,
        amounts,
        reason="made up",
        actor_ref="someone",
        correlation_id="made up",
        occurred_at=None,
    )
    assert {t.treatment_code: t.taxable_basis.amount for t in note.tax_snapshots} == {
        key: D(value) for key, value in expected.items()
    }
