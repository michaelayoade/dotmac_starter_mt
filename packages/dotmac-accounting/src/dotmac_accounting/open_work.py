"""What of accounting is still open: the module is not taken out of an app while a row
here matches (`ModuleManifest.still_open`). A condition that counts too much is
safe; one that misses money is not."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.modules import OpenWork

STILL_OPEN: Final = (
    OpenWork(
        "journal_entries",
        "status IN ('DRAFT', 'SUBMITTED', 'APPROVED')",
        "journals not booked; ended by posting or voiding them",
    ),
    OpenWork(
        "posting_intake_rows",
        "state IN ('received', 'waiting')",
        "entries waiting to be booked",
    ),
    OpenWork("refused_bookings", "settled_at IS NULL", "bookings refused and open"),
    OpenWork("money_exceptions", "record_id IS NOT NULL", "money findings to solve"),
    OpenWork("revaluations", "status = 'draft'", "revaluations to book or discard"),
    OpenWork("opening_sets", "status = 'draft'", "openings to book or discard"),
    OpenWork("year_closes", "status = 'draft'", "year closes to book or discard"),
    OpenWork(
        "unsettled_payments",
        "EXISTS (SELECT 1 FROM mod_accounting.journal_entries e "
        "WHERE e.tenant_id = unsettled_payments.tenant_id "
        "AND e.id = unsettled_payments.journal_id AND e.status = 'POSTED')",
        "foreign payments booked without their document; ended by reversing",
    ),
    OpenWork(
        "journal_repeats",
        "stopped IS NOT TRUE AND (until_on IS NULL OR next_on <= until_on)",
        "repeating entries running; ended by stopping them",
    ),
)
