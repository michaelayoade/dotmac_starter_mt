"""A leaver's papers go only to a private address they confirmed. Not run."""

from __future__ import annotations

from datetime import UTC, datetime

from dotmac_payroll import payroll_final_papers
from dotmac_people import final_letters, final_papers
from dotmac_people.manifest import module as people
from dotmac_people.settings import FINAL_PAPERS_BY_LINK

_AT = datetime(2026, 1, 1, tzinfo=UTC)


def test_sending_is_off_until_the_company_switches_it_on() -> None:
    assert FINAL_PAPERS_BY_LINK.default is False


def test_never_the_companys_mailbox_or_the_sign_in_address() -> None:
    found = [
        ("ada@firm.example", _AT),
        ("ada@mail.firm.example", _AT),
        ("work@other.example", _AT),
        ("ada@home.example", _AT),
    ]
    taken = final_papers.private_address(
        found, frozenset({"firm.example"}), "Work@other.example"
    )
    assert taken == ("ada@home.example", _AT)
    # no domain said: none can be told apart
    assert final_papers.private_address(found, frozenset(), "") is None


def test_the_sender_sees_the_address_half_hidden() -> None:
    assert final_papers.masked("ada@home.example") == "a***@h***.example"


def test_each_paper_keeps_its_owners_right_and_waits_seven_days() -> None:
    letters, payslip = final_letters._PURPOSE, payroll_final_papers._PURPOSE
    assert (letters.right, payslip.right) == ("people.employee.end", "payroll.run.read")
    assert letters.address_hours == payslip.address_hours == 168
    assert letters.code_asked and payslip.code_asked


def test_the_address_page_is_the_staff_account_page() -> None:
    assert final_papers.ADDRESS_PAGE.to.route_name == "account"


def test_setting_up_the_papers_has_a_right_nobody_holds_at_first() -> None:
    held = {p.code: p for p in people.permissions}
    assert held["people.final_papers.change"].default_roles == (
        "people.final_papers.change",
    )
    page = next(p for p in people.settings_pages if p.code == "people.final_papers")
    assert page.manage == "people.final_papers.change"
