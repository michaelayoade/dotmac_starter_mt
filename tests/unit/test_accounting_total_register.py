"""A daily total's VAT in the register follows whether the total counts (MF01,
V1 and V2). Written new, not run. Stand-ins: no database, no tax register."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting import total_vat
from dotmac_kernel.contributions import NothingInstalled

_NOW = datetime(2026, 3, 13, tzinfo=UTC)
_FIGURE = ["NGN", "2026-03-09", "VAT", "standard", "0.075", "output", False]


class _Register:
    """Holds what was recorded; the same reference again adds nothing."""

    def __init__(self) -> None:
        self.held: dict[str, list] = {}

    def record(self, db, tenant_id, *, source_ref, figures, now):
        self.held.setdefault(source_ref, figures)
        return True, ""

    def standing(self, db, tenant_id, total):
        refs = [ref for ref in self.held if f"{ref}:".startswith(f"{total}:")]
        taken = sum(":left-out" in ref for ref in refs)
        net = sum(
            (-1 if figure[6] else 1) * int(figure[8])
            for ref in refs
            for figure in self.held[ref]
        )
        figures = [[*_FIGURE, "0", str(net), "0"]] if net else []
        return figures, len(refs) - taken, taken

    def net(self) -> int:
        return sum(
            (-1 if figure[6] else 1) * int(figure[8])
            for figures in self.held.values()
            for figure in figures
        )


@pytest.fixture
def register(monkeypatch) -> _Register:
    found = _Register()
    monkeypatch.setattr(total_vat, "partner", lambda point: found)
    monkeypatch.setattr(total_vat, "words", lambda *a: {})
    return found


def _row():
    return SimpleNamespace(
        total_id="t",
        sender="s",
        currency="NGN",
        number=4,
        tax_words={},
        figures=[[*_FIGURE, "100", "7", "0"]],
        message=None,
    )


def test_in_out_in_and_out_again_each_counts_once(register) -> None:
    row, held = _row(), []
    for wanted in (True, True, False, False, True, False):
        assert total_vat.bring(None, uuid4(), row, wanted, _NOW) == (True, "")
        held.append(register.net())
    assert held == [7, 7, 0, 0, 7, 0]
    assert list(register.held) == [
        "total:t",
        "total:t:left-out",
        "total:t:2",
        "total:t:left-out:2",
    ]


def test_nothing_is_taken_out_that_was_never_put_in(register) -> None:
    assert total_vat.take_out(None, uuid4(), _row(), _NOW) == ""
    assert register.held == {}


def _placed(monkeypatch, found) -> tuple[str, SimpleNamespace]:
    row = _row()
    row.held, row.counts, row.vat_placed, row.vat_note = "", None, True, ""
    monkeypatch.setattr(total_vat, "partner", found)
    monkeypatch.setattr(total_vat, "words", lambda *a: {})
    db = SimpleNamespace(flush=lambda: None)
    return total_vat.put_in(db, uuid4(), row, _NOW), row


def test_a_press_is_told_why_the_register_does_not_take_the_vat(monkeypatch) -> None:
    """A4: the press then does nothing; the ordinary booking notes it instead."""
    refuses = SimpleNamespace(
        standing=lambda *a: ([], 0, 0),
        record=lambda *a, **k: (False, "no tax code VAT in NGN here"),
    )
    why, row = _placed(monkeypatch, lambda point: refuses)
    assert "no tax code VAT in NGN here" in why and not row.vat_placed


@pytest.mark.parametrize("installed", [False, True])
def test_without_tax_a_press_notes_the_vat_as_ever(monkeypatch, installed) -> None:
    """No module of that name, or one that is switched off."""

    def found(point):
        if not installed:
            raise NothingInstalled(point)

    why, row = _placed(monkeypatch, found)
    assert why == "" and not row.vat_placed
    assert "there is no tax register here" in row.vat_note
