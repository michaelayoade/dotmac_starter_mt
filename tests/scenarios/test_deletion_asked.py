"""A customer asks in their portal for their account to be deleted. Customer care
is told, closes the account by its own step and answers; nothing is erased. A
second customer withdraws, asks again and is refused. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_customers.contracts import CustomerCategory
from dotmac_customers.deletion import ASKED_NOTICE, DeletionRequest
from dotmac_customers.lists import LIST_SPEC
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.outside_switches import LISTS_DOMAIN
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_template_studio import mine
from sqlalchemy import select

from tests.scenarios.access import ADMIN, PASSWORD
from tests.scenarios.browser import browsers
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.portal_link import CHOOSE, chooses, confirms, enters, letter
from tests.scenarios.portal_open import opens_the_customer_portal
from tests.scenarios.portal_person import page_of, press, send

_WHY = "Unpaid visit still open"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def own_address(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("BRAND_APP_URL", "https://walk.example.org")
    reset_brand_cache()
    yield
    reset_brand_cache()


@pytest.mark.journey("J8")
def test_a_customer_asks_to_be_deleted(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    mail_to = [f"leaver-{n}-{held.run[:8]}@example.com" for n in (1, 2)]
    cast.hired("desk", "agent")

    def account_of(account: UUID) -> CustomerAccount:
        with cast.acting("desk", "agent") as ctx:
            row = ctx.db.get(CustomerAccount, account)
            assert row is not None
            ctx.db.expunge(row)
            return row

    def invited(number: int) -> UUID:
        with cast.acting("desk", "agent") as ctx:
            made = run_action(
                ctx,
                LIST_SPEC,
                "create",
                "",
                {
                    "kind": "person",
                    "category": next(iter(CustomerCategory)).value,
                    "first_name": "Walk",
                    "last_name": f"Leaver {number} {held.run[:8]}",
                    "email": mail_to[number],
                    "confirmed_new": "1",
                    "invite": '["yes"]',
                },
                None,
                key=f"{key}:customer:{number}",
            )
        return UUID(str(made.record_id))

    def asks(account: UUID, expect: int) -> str:
        with cast.outside("customer", account_of(account).party_id) as ctx:
            made = send(
                ctx,
                "account_deletion",
                for_account=str(account),
                set_note="We are moving abroad",
            )
            assert made.status_code == expect, made.status_code
            return (
                str(made.headers["location"])
                if expect == 303
                else bytes(made.body).decode()
            )

    def request_of(account: UUID) -> UUID:
        with cast.acting("desk", "agent") as ctx:
            return ctx.db.scalars(
                select(DeletionRequest.id).where(
                    DeletionRequest.tenant_id == ctx.tenant_id,
                    DeletionRequest.customer_id == account,
                    DeletionRequest.status == "asked",
                )
            ).one()

    def told() -> int:
        person = cast.hired("desk", "agent")
        with cast.acting("desk", "agent") as ctx:
            return [
                message.notice_code
                for message in mine.messages_of(ctx.db, ctx.tenant_id, person)
            ].count(ASKED_NOTICE.code)

    opens_the_customer_portal(cast)
    with browsers(cast) as another, mail_server(cast, database) as mail:
        mail.deliver()
        accounts = []
        for number in (0, 1):
            account = invited(number)
            accounts.append(account)
            confirms(
                another(), mail, mail_to[number], account_of(account).account_number
            )
            link = letter(mail, mail_to[number], CHOOSE)
            assert chooses(another(), link, PASSWORD) == 303
            assert enters(another, mail_to[number], PASSWORD) is not None
        first, second = accounts
        with cast.acting(*ADMIN) as ctx:
            upsert_by_key(
                ctx.db,
                LISTS_DOMAIN,
                "outside_customers.deletion.customer.create",
                "true",
                tenant_id=ctx.tenant_id,
            )

        # 1. asked; one waits at a time; care is told
        before = told()
        asks(first, 303)
        assert "Your request is waiting already" in asks(first, 200)
        assert told() == before + 1, "customer care was not told"
        asked = request_of(first)
        with (
            pytest.raises(ActionRefused) as refused,
            cast.acting("desk", "agent") as ctx,
        ):
            carry_out(ctx, DeletionRequest, "closed", asked, key=f"{key}:early")
        assert refused.value.reason == "customers.deletion.not_closed"
        assert str(account_of(first).status) != "closed", "the request closed it"

        # 2. closed by the account's own step, then answered
        mail.deliver()
        with cast.acting("desk", "agent") as ctx:
            carry_out(
                ctx,
                CustomerAccount,
                "close",
                first,
                key=f"{key}:close",
                reason="They asked to be deleted",
            )
        with cast.acting("desk", "agent") as ctx:
            carry_out(ctx, DeletionRequest, "closed", asked, key=f"{key}:answer")
        answers = [one.text for one in mail.deliver() if one.address == mail_to[0]]
        said = [t for t in answers if "the account is closed" in t]
        assert len(said) == 1 and "is not erased" in said[0], answers
        with cast.acting("desk", "agent") as ctx:
            kept = ctx.db.get(CustomerAccount, first)
            assert kept is not None, "the customer was erased"

        # 3. the second withdraws, asks again and is refused
        asks(second, 303)
        party = account_of(second).party_id
        withdrawn = request_of(second)
        with cast.outside("customer", party) as ctx:
            done = press(ctx, "account_deletion", withdrawn, "withdraw")
            assert done.status_code == 303, "not withdrawn"
        asks(second, 303)
        again = request_of(second)
        mail.deliver()
        with cast.acting("desk", "agent") as ctx:
            carry_out(
                ctx,
                DeletionRequest,
                "refuse",
                again,
                key=f"{key}:refuse",
                reason=_WHY,
            )
        answers = [one.text for one in mail.deliver() if one.address == mail_to[1]]
        assert [t for t in answers if "it was not done" in t], answers
        assert not [t for t in answers if _WHY in t], "the reason was mailed"
        with cast.outside("customer", party) as ctx:
            page = page_of(ctx, "account_deletion", again)
            assert "Refused" in page and _WHY not in page
        assert str(account_of(second).status) != "closed"
