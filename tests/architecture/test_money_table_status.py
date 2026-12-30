"""Module tables that hold amounts or quantities and state no money status.

A module that declares commands or money tables states a status for every table
it owns, or does not start. The modules that declare neither are listed here by
table, exactly, and the list may only shrink: a new such table states a status
(``ModuleManifest.money_tables``) instead of being added.

A declaring module states a kind and a status for every table, whatever its
columns: its manifest refuses to start otherwise, and a table it has but does not
list fails here. The list below is only for modules that declare nothing, where
number tables are found by column type:

Read from every source file of a package that names a table (``__tablename__``
or ``Table(``): a ``Numeric`` column (not ``Float``), or a whole-number column
named as an amount of money. The kernel is not a module and is not read.
"""

from __future__ import annotations

import importlib
import sys
from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import Column, Float, Integer, Numeric, Table

PACKAGES = Path(__file__).resolve().parents[2] / "packages"


def _holds_numbers(column: Column) -> bool:
    if isinstance(column.type, Numeric):
        return not isinstance(column.type, Float)
    return isinstance(column.type, Integer) and any(
        word in column.name for word in ("amount", "money")
    )


def _stated(package: str) -> set[str] | None:
    """The tables the module states a status for; None when it declares neither
    commands nor money tables."""
    try:
        manifest = importlib.import_module(f"{package}.manifest")
    except ModuleNotFoundError:
        return None
    declared = [
        value
        for value in vars(manifest).values()
        if getattr(value, "money_tables", None) or getattr(value, "commands", None)
    ]
    if not declared:
        return None
    return {item.table for value in declared for item in value.money_tables}


def _tables(packages: Path) -> Iterator[tuple[str, Table]]:
    for path in sorted(packages.glob("*/src/**/*.py")):
        relative = path.relative_to(packages).parts[2:]
        package = relative[0]
        if package == "dotmac_kernel" or "migrations" in relative:
            continue
        source = path.read_text(encoding="utf-8")
        if "__tablename__" not in source and "Table(" not in source:
            continue
        name = ".".join(relative).removesuffix(".py").removesuffix(".__init__")
        for value in vars(importlib.import_module(name)).values():
            if isinstance(value, type) and not value.__module__.startswith(package):
                continue  # another package's model, imported here
            table = value if isinstance(value, Table) else None
            table = getattr(value, "__table__", table)
            if isinstance(table, Table):
                yield package, table


def _without_a_status(packages: Path = PACKAGES) -> set[str]:
    """Number tables of modules that declare nothing."""
    return {
        f"{package}.{table.name}"
        for package, table in _tables(packages)
        if _stated(package) is None and any(map(_holds_numbers, table.columns))
    }


def _unstated_of_declaring(packages: Path = PACKAGES) -> set[str]:
    """Any table of a declaring module that its manifest does not state."""
    return {
        f"{package}.{table.name}"
        for package, table in _tables(packages)
        if (stated := _stated(package)) is not None and table.name not in stated
    }


def test_tables_without_a_status_only_shrink() -> None:
    found = _without_a_status()
    assert not sorted(found - WITHOUT_A_STATUS), "state a money status for these"
    assert not sorted(WITHOUT_A_STATUS - found), "take these off the list"


def test_a_module_that_declares_states_every_table_it_has() -> None:
    assert _unstated_of_declaring() == set()


def test_an_unlisted_table_of_a_declaring_module_fails_whatever_it_holds(
    tmp_path: Path,
) -> None:
    manifest = (
        "from types import SimpleNamespace as N\n"
        "module = N(money_tables=(N(table='other'),))\n"
    )
    columns = "Column('price_minor', String())"
    _planted(tmp_path, "planted_text", manifest, columns)
    sys.path.insert(0, str(tmp_path / "planted" / "src"))
    try:
        found = _unstated_of_declaring(tmp_path)
    finally:
        sys.path.remove(str(tmp_path / "planted" / "src"))
    assert found == {"planted_text.new_amounts"}


def _planted(
    root: Path,
    package: str,
    manifest: str,
    columns: str = "Column('value', Numeric(12, 2))",
) -> set[str]:
    """A package of one new number table, outside ``models.py``."""
    source = root / "planted" / "src" / package
    source.mkdir(parents=True)
    (source / "__init__.py").write_text("")
    (source / "manifest.py").write_text(manifest)
    (source / "amounts.py").write_text(
        "from sqlalchemy import Column, MetaData, Numeric, String, Table\n"
        f"new = Table('new_amounts', MetaData(), {columns})\n"
    )
    sys.path.insert(0, str(source.parent))
    try:
        return _without_a_status(root)
    finally:
        sys.path.remove(str(source.parent))


def test_a_new_number_table_without_a_status_fails(tmp_path: Path) -> None:
    found = _planted(tmp_path, "planted_unstated", "")
    assert found - WITHOUT_A_STATUS == {"planted_unstated.new_amounts"}


def test_a_new_number_table_with_a_status_passes(tmp_path: Path) -> None:
    manifest = (
        "from types import SimpleNamespace as N\n"
        "module = N(money_tables=(N(table='new_amounts'),))\n"
    )
    assert _planted(tmp_path, "planted_stated", manifest) == set()


WITHOUT_A_STATUS = frozenset(
    {
        "dotmac_accounting.journal_entries",
        "dotmac_accounting.journal_lines",
        "dotmac_accounting.posted_ledger_lines",
        "dotmac_analytics.metric_observations",
        "dotmac_analytics.metric_points",
        "dotmac_collections.payment_arrangement_exposures",
        "dotmac_collections.payment_arrangement_installments",
        "dotmac_collections.payment_arrangement_settlement_receipts",
        "dotmac_collections.payment_arrangement_settlement_reversals",
        "dotmac_collections.platform_payment_arrangement_exposures",
        "dotmac_collections.platform_payment_arrangement_installments",
        "dotmac_collections.platform_payment_arrangement_settlement_receipts",
        "dotmac_collections.platform_payment_arrangement_settlement_reversals",
        "dotmac_fiber_plant.splices",
        "dotmac_fx_policy.fx_rate_determinations",
        "dotmac_fx_policy.fx_rate_observations",
        "dotmac_media_observations.metric_observations",
        "dotmac_network_assurance.sla_evidence",
        "dotmac_network_observability.measurements",
        "dotmac_payables.credit_application_tax_releases",
        "dotmac_payables.credit_applications",
        "dotmac_payables.credit_note_lines",
        "dotmac_payables.credit_note_tax_splits",
        "dotmac_payables.credit_notes",
        "dotmac_payables.historical_credit_receipts",
        "dotmac_payables.historical_credit_settlements",
        "dotmac_payables.historical_settlements",
        "dotmac_payables.historical_tax_deferrals",
        "dotmac_payables.liability_events",
        "dotmac_payables.payment_obligations",
        "dotmac_payables.settlement_observations",
        "dotmac_payables.supplier_invoice_lines",
        "dotmac_payables.supplier_invoices",
        "dotmac_payables.supplier_payment_allocations",
        "dotmac_payables.supplier_payment_tax_releases",
        "dotmac_payables.supplier_payment_withholdings",
        "dotmac_payables.supplier_payments",
        "dotmac_payments.payment_cash_outcomes",
        "dotmac_payments.payment_confirmations",
        "dotmac_payments.payment_intents",
        "dotmac_payments.payment_transfer_proofs",
        "dotmac_payments.provider_cash_qualifications",
        "dotmac_payments.refund_instructions",
        "dotmac_payroll.pay_structure_rules",
        "dotmac_payroll.payroll_calculation_lines",
        "dotmac_payroll.payroll_calculations",
        "dotmac_payroll.payroll_liabilities",
        "dotmac_payroll.payroll_liability_adjustments",
        "dotmac_payroll.payroll_liability_settlements",
        "dotmac_payroll.payroll_settlement_reversals",
        "dotmac_procurement.bid_evaluations",
        "dotmac_procurement.bid_lines",
        "dotmac_procurement.bid_submissions",
        "dotmac_procurement.purchase_order_lines",
        "dotmac_procurement.purchase_orders",
        "dotmac_procurement.purchase_requisition_lines",
        "dotmac_procurement.purchase_requisitions",
        "dotmac_procurement.sourcing_event_lines",
        "dotmac_procurement.sourcing_events",
        "dotmac_sales.leads",
        "dotmac_sales.quote_discount_revisions",
        "dotmac_sales.quote_lines",
        "dotmac_sales.quotes",
        "dotmac_subscriptions.offer_version_prices",
        "dotmac_subscriptions.platform_offer_version_prices",
        "dotmac_subscriptions.platform_recurring_charge_occurrences",
        "dotmac_subscriptions.platform_subscription_billing_arrangements",
        "dotmac_subscriptions.platform_subscription_billing_grants",
        "dotmac_subscriptions.platform_subscription_contract_lines",
        "dotmac_subscriptions.platform_subscription_contract_versions",
        "dotmac_subscriptions.recurring_charge_occurrences",
        "dotmac_subscriptions.subscription_billing_arrangements",
        "dotmac_subscriptions.subscription_billing_grants",
        "dotmac_subscriptions.subscription_contract_lines",
        "dotmac_subscriptions.subscription_contract_versions",
        "dotmac_subscriptions.subscription_line_charges",
        "dotmac_surveys.surveys",
        "dotmac_tax.statutory_report_boxes",
        "dotmac_tax.statutory_report_values",
        "dotmac_tax.statutory_reports",
        "dotmac_tax.tax_determination_dependencies",
        "dotmac_tax.tax_determination_lines",
        "dotmac_tax.tax_determination_sets",
        "dotmac_tax.tax_determinations",
        "dotmac_tax.tax_returns",
        "dotmac_tax.tax_rule_bands",
        "dotmac_tax.tax_rules",
    }
)
