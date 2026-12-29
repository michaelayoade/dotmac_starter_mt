"""The messages' starting texts. An organisation changes, switches off or puts
back each one where its message templates are."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.message_texts import MessageText

_PAY: Final = "{how_to_pay}"

TEXTS: Final = (
    MessageText(
        "collections.due_soon",
        "Payment due soon: {invoice}",
        "A short reminder of what is due:\n\n{invoices}\n\nTotal: {total}.\n\n"
        f"{_PAY}\n\nThank you.",
    ),
    MessageText(
        "collections.due_today",
        "Payment due today: {invoice}",
        "Payment is due today:\n\n{invoices}\n\nTotal: {total}.\n\n"
        f"{_PAY}\n\nIf you have already paid, thank you.",
    ),
    MessageText(
        "collections.overdue",
        "Payment overdue: {invoice}",
        "This is still open:\n\n{invoices}\n\nTotal: {total}.\n\n"
        f"{_PAY}\n\nIf you have already paid, thank you.",
    ),
    MessageText(
        "collections.warning",
        "Your service stops on {stops_on} unless you pay",
        "This is still open:\n\n{invoices}\n\nTotal: {total}. Please pay before "
        "{stops_on}, or your service will be stopped.\n\n"
        f"{_PAY}\n\nIf you have already paid, or something is wrong with an "
        "invoice, please tell us.",
    ),
    MessageText(
        "collections.stopped",
        "Your service is being stopped: {invoice} unpaid",
        "These were unpaid today, so your service is being stopped:\n\n"
        "{invoices}\n\nTotal: {total}.\n\n"
        f"{_PAY}\n\nThe stop is lifted once nothing is overdue.",
    ),
)

__all__ = ["TEXTS"]
