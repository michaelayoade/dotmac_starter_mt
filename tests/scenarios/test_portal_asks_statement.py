"""A customer makes a statement of their own account for days they choose: the
statement staff make, given as a file that is opened and read.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from io import BytesIO
from uuid import UUID

import pytest
from dotmac_billing.account_pages import ACCOUNT
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.doctype_resource import paper_of
from dotmac_kernel.exceptions import NotFoundError
from dotmac_kernel.list_action import ActionNotFound
from dotmac_kernel.lists import ActionRefused, FieldErrors
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from pypdf import PdfReader

from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.portal_person import take_paper
from tests.scenarios.roles import SETUP


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J43")
@pytest.mark.journey("E15")
def test_a_customer_takes_a_statement_for_the_days_they_choose(cast: Cast) -> None:
    mine, theirs = Held(), Held()
    invoiced(cast, mine, f"walk:{mine.run}", "postpaid")
    invoiced(cast, theirs, f"walk:{theirs.run}", "postpaid", beside=mine)
    own = UUID(mine.ids["account_of_customer"])
    with cast.staff("setup", SETUP) as ctx:
        party = ctx.db.get(CustomerAccount, UUID(mine.ids["customer"])).party_id
    # the company hasn't switched it on: neither button gives a paper
    with cast.outside("customer", party) as ctx:
        for paper in ("statement_copy", "statement_period"):
            with pytest.raises(ActionNotFound):
                paper_of(ctx, ACCOUNT, paper, own, {})
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain("billing"),
            "portal_statements",
            "true",
            tenant_id=ctx.tenant_id,
        )
    other = UUID(theirs.ids["account_of_customer"])
    with cast.outside("customer", party) as ctx:
        today = ctx.now.date().isoformat()
        given = {"first_day": today, "last_day": today}
        made = paper_of(ctx, ACCOUNT, "statement_period", own, given)
        assert today in made.name and made.body
        pages = PdfReader(BytesIO(made.body)).pages
        text = " ".join(page.extract_text() for page in pages)
        assert "Statement of account" in text and today in text, text
        assert theirs.run[:8] not in text, "another customer is on it"
        # the other button: the last months, with nothing asked
        copy = paper_of(ctx, ACCOUNT, "statement_copy", own, {})
        assert PdfReader(BytesIO(copy.body)).pages, "no statement of the last months"
        with pytest.raises(FieldErrors):  # no days said
            paper_of(ctx, ACCOUNT, "statement_period", own, {})
        with pytest.raises(ActionRefused):
            paper_of(
                ctx,
                ACCOUNT,
                "statement_period",
                own,
                {"first_day": today, "last_day": "2000-01-01"},
            )
        for first, last in (("2000-01-01", today), (today, "9999-12-31")):
            with pytest.raises(ActionRefused):  # too many months; after today
                paper_of(
                    ctx,
                    ACCOUNT,
                    "statement_period",
                    own,
                    {"first_day": first, "last_day": last},
                )
        # another customer's account is not there, for either paper
        for paper in ("statement_copy", "statement_period"):
            with pytest.raises(NotFoundError):
                take_paper(ctx, "billing.billing_account", other, paper, **given)
