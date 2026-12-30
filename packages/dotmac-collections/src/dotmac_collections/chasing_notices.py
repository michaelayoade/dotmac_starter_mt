"""The kinds of message chasing sends, declared for the notices module."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.notice_road import NoticeDeclaration

from dotmac_collections import chasing


def _notice(code: str, label: str, *, warns_of_stop: bool = False) -> NoticeDeclaration:
    return NoticeDeclaration(
        code=f"collections.{code}",
        label=label,
        variables=(
            "invoice",
            "invoices",
            "owed",
            "total",
            "due_on",
            "stops_on",
            "how_to_pay",
        ),
        audiences=("customer",),
        outside=("customer",),
        still_valid=chasing.withdraw_reason,
        must_check=True,
        warns_of_stop=warns_of_stop,
        types={"due_on": "date", "stops_on": "date"},
        sample={
            "invoice": "INV-000001",
            "invoices": "INV-000001: XXX 100.00, due 31 January 2027",
            "owed": "XXX 100.00",
            "total": "XXX 100.00",
            "due_on": "2027-01-31",
            "stops_on": "2027-02-07",
            "how_to_pay": "Please pay from your account online.",
        },
    )


NOTICES: Final = (
    _notice("due_soon", "Invoice due soon"),
    _notice("due_today", "Invoice due today"),
    _notice("overdue", "Invoice overdue"),
    _notice("warning", "Service stops for an unpaid invoice", warns_of_stop=True),
    _notice("stopped", "Service stopped for an unpaid invoice"),
)

__all__ = ["NOTICES"]
