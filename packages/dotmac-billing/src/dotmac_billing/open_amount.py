"""What an issued invoice is still owed, in SQL: the one place for it, with the
contributions the database's own room function counts. Every list, check and
report uses it, so none shows a paid invoice as open."""

from __future__ import annotations

from dotmac_billing.models import SCHEMA


def open_amount(*, prefix: str = "", until: bool = False, row: str = "d") -> str:
    """An SQL expression over the invoice row, named ``row`` in the query.

    ``prefix`` is ``"platform_"`` for the platform's own tables, which have no
    organisation. ``until``: as it stood at ``:until``.
    """

    def of(alias: str) -> str:
        return "" if prefix else f" AND {alias}.tenant_id = {row}.tenant_id"

    def by(alias: str, column: str = "created_at") -> str:
        return f" AND {alias}.{column} < :until" if until else ""

    def table(name: str) -> str:
        return f"{SCHEMA}.{prefix}{name}"

    def on_invoice(name: str, column: str) -> str:
        return (
            f"coalesce((SELECT sum(x.{column}) FROM {table(name)} x"
            f" WHERE x.document_id = {row}.id{of('x')}{by('x')}), 0)"
        )

    def voided(document: str) -> str:
        """A void is an event; the document's own row still reads issued."""
        return (
            f"EXISTS (SELECT 1 FROM {table('document_events')} v"
            f" WHERE v.document_id = {document}.id{of('v')}"
            f" AND v.event_kind = 'voided'{by('v', 'occurred_at')})"
        )

    made = "c.issued_at < :until" if until else "c.lifecycle = 'issued'"
    credited = f"{made} AND NOT {voided('c')}"
    base = (
        f"coalesce((SELECT b.initial_receivable FROM "
        f"{table('opening_receivable_bases')} b"
        f" WHERE b.document_id = {row}.id{of('b')}), {row}.grand_total)"
    )
    taken_back = (
        f"EXISTS (SELECT 1 FROM {table('opening_receivable_bases')} b"
        f" JOIN {table('opening_import_receipts')} r"
        f" ON r.original_receipt_id = b.receipt_id{of('r')}"
        f" WHERE b.document_id = {row}.id{of('b')}{by('r')})"
    )
    credit_notes = (
        f"coalesce((SELECT sum(c.grand_total) FROM {table('documents')} c"
        f" WHERE c.credits_document_id = {row}.id{of('c')} AND {credited}), 0)"
    )
    # credit and opening credit carry their own sign; money and tax lower
    return (
        f"(CASE WHEN {voided(row)} OR {taken_back} THEN 0 ELSE {base}"
        f" - {on_invoice('allocation_effects', 'amount_delta')}"
        f" - {credit_notes}"
        f" + {on_invoice('non_cash_credit_effects', 'availability_delta')}"
        f" + {on_invoice('opening_cash_effects', 'amount_delta')}"
        f" - {on_invoice('withholding_discharges', 'amount_delta')}"
        " END)"
    )


def withholding_kept(row: str = "d") -> str:
    """What the customer is expected to keep back of the invoice row ``row`` and
    nothing had settled or released by ``:until``. It is open in the books, and
    waits for their certificate: never late. Organisations only."""

    def total(name: str, column: str, by: str = "") -> str:
        until = f" AND x.{by} < :until" if by else ""
        return (
            f"coalesce((SELECT sum(x.{column}) FROM {SCHEMA}.{name} x"
            f" WHERE x.tenant_id = {row}.tenant_id"
            f" AND x.document_id = {row}.id{until}), 0)"
        )

    return (
        f"greatest({total('document_withholding_components', 'tax_amount')}"
        f" - {total('withholding_discharges', 'amount_delta', 'created_at')}"
        f" - {total('withholding_releases', 'amount_delta', 'recorded_at')}, 0)"
    )
