"""Legal pages: nothing shipped, published is final, acceptance is kept."""

from __future__ import annotations

from dotmac_customers import legal, lists


def test_a_published_version_has_no_way_back() -> None:
    steps = legal.LegalVersion.__kind__.lifecycle.actions
    assert [(s.code, s.from_states, s.to) for s in steps] == [
        ("publish", ("draft",), "published"),
        ("take_down", ("published",), "withdrawn"),
    ]


def test_the_public_address_and_the_staff_record() -> None:
    assert [r.path for r in legal.public_router.routes] == ["/legal", "/legal/file"]
    assert legal.RECORD_ACCEPTANCE in lists.ACTIONS


def test_the_customer_may_accept_their_own_and_nothing_else() -> None:
    (said,) = legal.LegalAcceptance.__kind__.shown
    assert said.account == "account_id"
    assert said.actions == ("accept",)


def test_the_job_and_its_reminder_setting() -> None:
    from dotmac_customers.legal_jobs import REMINDER_DAYS
    from dotmac_customers.manifest import module

    assert [j.code for j in module.jobs] == ["customers.terms"]
    assert REMINDER_DAYS.default == 7
