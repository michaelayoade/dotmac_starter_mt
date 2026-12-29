"""A customer's contract, from the customer's opening to their signature.

A seller opens the customer. The administrator invites them, and they confirm
their own address by the link and its code. The commercial manager writes the
contract, puts its service on it, makes the version to sign and a signing link,
and the customer signs it with a code sent to the address they confirmed.

Stood in: the mail server, and the installation's own address. Written new, not
run.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest
from dotmac_commercial_agreements import contract_link
from dotmac_commercial_agreements.contract_models import (
    ContractVersion,
    CustomerContract,
)
from dotmac_customers.contracts import CustomerCategory
from dotmac_customers.lists import LIST_SPEC
from dotmac_kernel import access_links, page_addresses
from dotmac_kernel.list_action import run_action
from dotmac_kernel.outside_switches import link_switch
from dotmac_kernel.record_actions import taking
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from app.example.assembly import assembly
from tests.scenarios.journey import Held, act, make
from tests.scenarios.outgoing_mail import MailServer, mail_server
from tests.scenarios.people import Cast, pressable
from tests.scenarios.portal_open import opens_the_customer_portal

#: The application's own address, a stand-in: entered once per installation.
APP = "https://app.example.net"
_TOKEN = r"#([A-Za-z0-9_-]{20,})"
_CODE = r"Your code: ([0-9]{6})"
#: The first administrator holds every right.
BOSS = ("first administrator", "staff")
SELLER = ("the seller", "sales")
MANAGER = ("the commercial manager", "commercial_manager")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _letters(mail: MailServer, address: str) -> list[str]:
    return [one.text for one in mail.deliver() if one.address == address]


def _token_of(texts: list[str]) -> str:
    found = [match[1] for text in texts if (match := re.search(_TOKEN, text))]
    assert len(found) == 1, f"not one link: {len(found)}"
    return found[0]


def _opened(
    cast: Cast, mail: MailServer, address: str, token: str, *, fact: str = ""
) -> str:
    """The visitor asks a code and types it: the value of their visit. A wrong
    code gets nothing first."""
    visitor = {"tenant_id": cast.organisation, "client": "walk"}
    with tenant_session(cast.engine, cast.organisation) as db:
        access_links.send_code(db, token=token, browser="theirs", **visitor)
    codes = [
        match[1]
        for text in _letters(mail, address)
        if (match := re.search(_CODE, text))
    ]
    assert len(codes) == 1, "no code came to their address"
    wrong = f"{(int(codes[0]) + 1) % 10**6:06d}"
    with tenant_session(cast.engine, cast.organisation) as db:
        refused = access_links.take_code(
            db,
            token=token,
            browser="theirs",
            code=wrong,
            fact=fact,
            **visitor,
        )
    assert refused is None, "a wrong code opened the link"
    with tenant_session(cast.engine, cast.organisation) as db:
        visit = access_links.take_code(
            db,
            token=token,
            browser="theirs",
            code=codes[0],
            fact=fact,
            **visitor,
        )
    assert visit, "the right code does not open the link"
    return visit


def _sends(cast: Cast, visit: str, given: dict[str, str]) -> None:
    with tenant_session(cast.engine, cast.organisation) as db:
        done = access_links.act_on(
            db,
            tenant_id=cast.organisation,
            value=visit,
            visit=True,
            given=given,
            client="walk",
        )
    assert done is not None, "the link's answer was not taken"


@pytest.mark.journey("E13")
def test_a_customer_signs_their_contract(cast: Cast, database: dict[str, str]) -> None:
    opens_the_customer_portal(cast)
    held = Held()
    key = f"walk:{held.run}"
    address = f"signer-{held.run[:8]}@example.com"
    service = f"Made-up managed line {held.run[:6]}"
    access_links.check_link_purposes(assembly.modules)

    with (
        planted(page_addresses, "typed_address", lambda db: APP),
        mail_server(cast, database) as mail,
    ):
        cast.switch_on(link_switch(contract_link.SIGN))
        with cast.acting(*SELLER) as ctx:
            made = run_action(
                ctx,
                LIST_SPEC,
                "create",
                "",
                {
                    "kind": "person",
                    "category": next(iter(CustomerCategory)).value,
                    "first_name": "Walk",
                    "last_name": f"Signer {held.run[:8]}",
                    "email": address,
                },
                None,
                key=f"{key}:customer",
            )
        held.ids["customer"] = str(made.record_id)

        # the customer's own address, confirmed by them and by nobody else
        with cast.acting(*BOSS) as ctx, taking() as shown:
            account = held.ids["customer"]
            version = LIST_SPEC.version
            assert version is not None and version.read is not None
            run_action(
                ctx,
                LIST_SPEC,
                "invite_to_portal",
                account,
                {"email": ""},
                version.read(ctx, account),
                key=f"{key}:invite",
            )
        assert len(shown) == 1, "no reference was shown"
        reference = shown[0].value
        token = _token_of(_letters(mail, address))
        visit = _opened(cast, mail, address, token, fact=reference)
        _sends(cast, visit, {"answer": "yes"})

        with cast.acting(*MANAGER) as ctx:
            today = ctx.now.date()
            make(
                ctx,
                held,
                f"{key}:contract",
                "contract",
                "customer_contract",
                given={
                    "customer_id": held.ids["customer"],
                    "title": f"Made-up service agreement {held.run[:6]}",
                    "starts_on": today.isoformat(),
                    "ends_on": (today + timedelta(days=365)).isoformat(),
                    "renews_months": "0",
                    "notice_days": "30",
                    "wording_id": "",
                },
            )
        with cast.acting(*MANAGER) as ctx:
            make(
                ctx,
                held,
                f"{key}:service",
                "service",
                "contract_service",
                given={
                    "contract_id": held.ids["contract"],
                    "subscription_id": "",
                    "description": service,
                },
            )
        with cast.acting(*MANAGER) as ctx:
            act(
                ctx,
                held,
                f"{key}:version",
                "contract",
                "customer_contract",
                "new_version",
                values={
                    "wording": "Made-up terms of the agreement.",
                    "new_end": (today + timedelta(days=365)).isoformat(),
                    "new_renews": "0",
                    "new_notice": "30",
                },
            )
            version = ctx.db.scalars(
                select(ContractVersion).where(
                    ContractVersion.tenant_id == ctx.tenant_id,
                    ContractVersion.contract_id == UUID(held.ids["contract"]),
                )
            ).one()
            assert f"- {service}" in version.body, "the service is not in the text"
            assert version.signed_at is None
            held.ids["version"] = str(version.id)
            offered = pressable(ctx, "customer_contract", held.ids["contract"])
            assert "cancel" in offered and "give_notice" not in offered

        with cast.acting(*MANAGER) as ctx, taking() as shown:
            act(
                ctx,
                held,
                f"{key}:link",
                "version",
                "contract_version",
                "signing_link",
            )
        assert len(shown) == 1, "no link was shown"
        link = shown[0].value
        assert link.startswith(APP), "the link does not lead to the application"
        token = _token_of([link])
        visit = _opened(cast, mail, address, token)
        _sends(cast, visit, {"name": "Walk Signer"})

        with cast.acting(*MANAGER) as ctx:
            version = ctx.db.get(ContractVersion, UUID(held.ids["version"]))
            assert version.signed_at is not None, "the signature was not kept"
            assert version.signed_name == "Walk Signer"
            row = ctx.db.get(CustomerContract, UUID(held.ids["contract"]))
            assert row.status == "open"
            offered = pressable(ctx, "customer_contract", held.ids["contract"])
            # a signed contract is ended by notice, no longer cancelled
            assert "give_notice" in offered and "cancel" not in offered
