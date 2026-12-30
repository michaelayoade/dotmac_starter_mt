"""Every billing record says how it ends; fixed only where the database agrees."""

from __future__ import annotations

from dotmac_billing import book_records, record_kinds  # noqa: F401
from dotmac_billing.manifest import module  # noqa: F401
from dotmac_kernel import doctype

#: Its own commands change these rows.
CHANGING = {"billing_credit_wait", "billing_opening_window", "funding_hold"}


def _kinds():
    return {
        code: kind
        for code, (kind, model) in doctype._KINDS.items()
        if model.__module__.startswith("dotmac_billing.")
    }


def test_every_record_says_how_it_ends() -> None:
    # a draft that never left its first status is worked out to the bin
    silent = [
        code
        for code, kind in _kinds().items()
        if not kind.ends and not kind.fixed and code != "invoice_draft"
    ]
    assert silent == []


def test_a_row_its_commands_change_is_not_called_fixed() -> None:
    assert [c for c, k in _kinds().items() if c in CHANGING and k.fixed] == []
