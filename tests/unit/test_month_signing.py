"""A closed month's reports and who signed; the two declared messages."""

from __future__ import annotations

from dotmac_accounting import month_signing, notices
from dotmac_accounting.manifest import module
from dotmac_accounting.models import FiscalPeriod
from dotmac_accounting.posting_settings import MONTH_TELL


def test_only_a_closed_month_takes_and_keeps_reports() -> None:
    assert FiscalPeriod.__kind__.files == month_signing.CLOSED
    assert month_signing.KEPT_REPORTS.statuses == month_signing.CLOSED


def test_the_messages_are_declared_for_staff_somebody_names() -> None:
    declared = {
        item.entry.code
        for item in module.contributions
        if item.point == "template_studio.declared"
    }
    assert declared == {notices.CLOSED, notices.REOPENED}
    assert all(item.audiences == ("staff",) for item in notices.NOTICES)


def test_the_messages_are_off_until_switched_on_and_have_a_text() -> None:
    assert MONTH_TELL.default is False
    assert {text.code for text in notices.TEXTS} == {notices.CLOSED, notices.REOPENED}
