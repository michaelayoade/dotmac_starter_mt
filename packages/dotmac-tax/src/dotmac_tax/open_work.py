"""What of tax is still open: the module is not taken out of an app while a row
here matches (`ModuleManifest.still_open`). A condition that counts too much is
safe; one that misses money is not."""

# ruff: noqa: S608 -- conditions built from this module's own declared names
from __future__ import annotations

from typing import Final

from dotmac_kernel.modules import OpenWork

_S: Final = "mod_tax"
_OF: Final = "obligation_id = tax_filing_obligations.id"

STILL_OPEN: Final = (
    OpenWork(
        "tax_filing_obligations",
        "status = 'open' AND period_start <= CURRENT_DATE",
        "periods to file; ended by filing the return",
    ),
    OpenWork(
        "tax_filing_obligations",
        # what the latest filed return says, against what stands paid
        f"(SELECT r.payable_amount FROM {_S}.tax_returns r WHERE r.{_OF} "
        "AND r.status IN ('filed', 'accepted') "
        "ORDER BY r.filed_at DESC LIMIT 1) <> "
        f"(SELECT coalesce(sum(p.tax_amount), 0) FROM {_S}.tax_payments p "
        f"WHERE p.{_OF} AND p.status = 'recorded')",
        "tax filed and not paid as filed",
    ),
    OpenWork(
        "tax_determinations",
        "tax_amount <> 0 AND NOT EXISTS (SELECT 1 "
        f"FROM {_S}.tax_filing_obligations o "
        f"JOIN {_S}.statutory_report_definitions d "
        "ON d.tenant_id = o.tenant_id AND d.id = o.definition_id "
        "WHERE o.tenant_id = tax_determinations.tenant_id "
        "AND d.jurisdiction_id = tax_determinations.jurisdiction_id "
        "AND tax_determinations.occurred_on "
        "BETWEEN o.period_start AND o.period_end "
        # tax owed needs a box for it, or the period files without it
        "AND (tax_determinations.transaction_side IN "
        "('input', 'withheld_from_us') OR EXISTS (SELECT 1 "
        f"FROM {_S}.statutory_report_boxes b "
        "WHERE b.tenant_id = d.tenant_id AND b.definition_id = d.id "
        "AND b.tax_code_id = tax_determinations.tax_code_id "
        "AND (b.side IS NULL OR b.side = tax_determinations.transaction_side))))",
        "tax charged that no filing period holds; ended by a return layout",
    ),
    OpenWork(
        # dated in a period already filed and held by no return: it goes in the
        # next one (`service._late_sets`), which may not be made yet
        "tax_determinations",
        "tax_amount <> 0 AND transaction_side <> 'withheld_from_us' "
        "AND EXISTS (SELECT 1 "
        f"FROM {_S}.tax_filing_obligations o "
        f"JOIN {_S}.statutory_report_definitions d "
        "ON d.tenant_id = o.tenant_id AND d.id = o.definition_id "
        f"JOIN {_S}.statutory_report_boxes b "
        "ON b.tenant_id = d.tenant_id AND b.definition_id = d.id "
        f"JOIN {_S}.tax_returns r "
        "ON r.tenant_id = o.tenant_id AND r.obligation_id = o.id "
        f"JOIN {_S}.statutory_reports p "
        "ON p.tenant_id = r.tenant_id AND p.id = r.report_id "
        "WHERE o.tenant_id = tax_determinations.tenant_id "
        "AND d.jurisdiction_id = tax_determinations.jurisdiction_id "
        "AND b.tax_code_id = tax_determinations.tax_code_id "
        # a box of one side takes nothing from the other
        "AND (b.side IS NULL OR b.side = tax_determinations.transaction_side) "
        "AND tax_determinations.occurred_on "
        "BETWEEN o.period_start AND o.period_end "
        "AND r.status IN ('filed', 'accepted') "
        # a return filed without recorded lines holds what there was then
        f"AND (EXISTS (SELECT 1 FROM {_S}.statutory_report_lines s "
        "WHERE s.tenant_id = p.tenant_id AND s.report_id = p.id) "
        "OR tax_determinations.determined_at > p.generated_at)) "
        f"AND NOT EXISTS (SELECT 1 FROM {_S}.tax_return_lines l "
        "WHERE l.tenant_id = tax_determinations.tenant_id "
        "AND l.determination_set_id = tax_determinations.determination_set_id "
        "AND l.tax_code_id = tax_determinations.tax_code_id)",
        "tax of a filed period that no return holds; ended by the next return",
    ),
    OpenWork(
        "tax_returns",
        "status = 'rejected'",
        "returns the authority rejected; ended by correcting them",
    ),
)
