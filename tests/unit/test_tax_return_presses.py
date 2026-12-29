"""A return's buttons go by their own commands; filing and rejection book."""

from __future__ import annotations

from dotmac_kernel.record_actions import wired_commands
from dotmac_tax.manifest import module  # noqa: F401 - wires the buttons
from dotmac_tax.models import TaxFilingObligation, TaxReturn, TaxReturnLine


def _commands() -> dict[str, object]:
    return {c.name: c for c in wired_commands() if c.record is TaxReturn}


def test_filing_and_rejection_book_after_the_status() -> None:
    commands = _commands()
    for code, command in commands.items():
        assert command.then == code.endswith((".file", ".reject")), code


def test_every_money_row_a_button_changes_is_declared() -> None:
    commands = _commands()
    (file,) = (c for name, c in commands.items() if name.endswith(".file"))
    assert {TaxReturn, TaxFilingObligation, TaxReturnLine} <= set(file.writes)
