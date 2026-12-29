"""The words of the fields on the accounting settings pages: what each does.

The settings area looks a field's words up by id; without them a field shows
unnamed.
"""

from __future__ import annotations

from typing import Final

from dotmac_kernel.web_surfaces import LocalizedText

_FIELDS: Final = {
    "hand_on_module_accounts": (
        "Allow journals by hand on accounts that modules book to"
    ),
    "journal_second_person": (
        "Somebody else must approve a journal before it is posted"
    ),
    "void_second_person": "Somebody else must approve voiding a draft journal",
    "journal_number_prefix": (
        "Text before the number of each journal booked from a module"
    ),
    "journal_file_month_open": "A journal from a file needs an open month",
    "month_opens_by_itself": "Open a month by itself when its time comes",
    "month_open_days_before": "Days before its first day that a month opens",
    "month_close_needs_approval": (
        "Somebody else must approve closing, reopening or locking a month"
    ),
    "month_totals_control": ("Daily totals that differ or are missing, at month close"),
    "month_vat_control": "VAT register that differs from the ledger, at month close",
    "close_with_open_items": "Let a month close while entries of it are not booked",
    "month_tell": "Send a message when a month is closed or opened again",
    "closed_period_policy": "What happens to a daily total for a closed month",
    "total_wait_days": (
        "Days a total waits for the one it pays off before it is reported"
    ),
    "over_budget": "What happens to a purchase request over budget",
    "settle_seconds": "Seconds after a day ends before its summary is compared",
    "resummarize_days": "Days back that day summaries are looked over",
    "rescan_days": "Days after which a reconciled day is checked again",
    "rescan_batch": "The most day summaries one new check reads",
    "control_figure_late_hours": (
        "Hours a control figure or a total may be missing before it is reported"
    ),
    "restore_wait_days": "Days a total waits after a restore before a person is asked",
}
_OPTIONS: Final = {
    "closed_period_policy_hold": "Wait until the month is reopened",
    "closed_period_policy_next_open_period": (
        "Book it in the first open month, keeping its date"
    ),
    "over_budget_warn": "Take it, with a warning",
    "over_budget_refuse": "Don't take it",
    "month_totals_control_block": "Don't close the month",
    "month_totals_control_reason": "Close it when the person says why",
    "month_vat_control_block": "Don't close the month",
    "month_vat_control_reason": "Close it when the person says why",
}
FIELD_WORDS: Final = (
    *(
        LocalizedText(f"accounting.field_accounting_posting_{key}", said)
        for key, said in _FIELDS.items()
    ),
    *(
        LocalizedText(f"accounting.option_accounting_posting_{key}", said)
        for key, said in _OPTIONS.items()
    ),
)

__all__ = ["FIELD_WORDS"]
