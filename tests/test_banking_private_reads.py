"""Banking says the word for its private reads. Made-up nothing: declarations
only. Written, not run (no tests until phase 13); each road against a database
(list, record page, private page, download, matching page) is not covered.
"""

from dotmac_banking import manifest, private_lines
from dotmac_kernel.doctype import kind_named


def test_the_history_line_is_declared():
    assert private_lines.PRIVATE_READ in manifest.module.audit_actions


def test_the_kinds_banking_names_exist():
    # record_shown does nothing for a kind it does not know
    for code in ("bank_statement_line", "bank_payment", "cash_observation"):
        assert kind_named(code) is not None


def test_a_private_note_is_unreadable_without_its_right():
    from datetime import date
    from decimal import Decimal
    from uuid import uuid4

    from dotmac_banking.matching import Candidate, unreadable

    note, plain = (
        Candidate(uuid4(), date(2026, 8, 1), Decimal("10.00"), False, False, 0, "", k)
        for k in ("salary", "")
    )
    assert unreadable([note, plain], lambda right: False) == [note]
    assert unreadable([note], lambda right: right == private_lines.NO_LIST) == []


def test_one_hidden_line_has_no_figure():
    assert "10.00" not in private_lines.private_words(1, "10.00", "NGN")
    assert "30.00" in private_lines.private_words(2, "30.00", "NGN")
