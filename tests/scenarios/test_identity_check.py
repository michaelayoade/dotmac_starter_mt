"""A customer's identity: the desk types the number and records their consent and
the administrator asks the provider. One answer does not match and is accepted
with a reason; one matches and there is nothing to accept. Every step is a
press; the record's page says what stands.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_customers.contracts import CustomerCategory
from dotmac_customers.lists import LIST_SPEC
from dotmac_customers.models import CustomerAccount
from dotmac_kernel import settings_crypto as sc
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.doctype_resource import write_secret
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.browser import browsers, said
from tests.scenarios.identity_provider import identity_provider
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast, pressable
from tests.scenarios.staff_browser import signs_in
from tests.test_integration_organisation_pg import _activate, _key

DESK = ("front desk", "agent")
ADMIN = ("administrator", "admin")
NUMBER = "12345678901"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def app_key(database: dict[str, str]) -> Iterator[None]:
    """The key the connection's secret and the number are sealed with."""
    key = _key("ak-walk-identity")
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield
    sc.clear_app_keys()


@pytest.fixture
def own_address(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("BRAND_APP_URL", "https://walk.example.org")
    reset_brand_cache()
    yield
    reset_brand_cache()


def _asked(cast: Cast, held: Held, key: str, surname: str) -> str:
    """A customer whose identity the desk typed and they consented to, ready to
    be asked about. Returns the identity record."""
    with cast.acting(*DESK) as ctx:
        account_id = run_action(
            ctx,
            LIST_SPEC,
            "create",
            "",
            {
                "kind": "person",
                "category": next(iter(CustomerCategory)).value,
                "first_name": "Made-up",
                "last_name": surname,
                "phone": f"0800{int(held.run[:6], 16):08d}"[:11],
                "email": f"identity-{held.run[:8]}@example.com",
            },
            None,
            key=f"{key}:customer",
        ).record_id
        party = ctx.db.get(CustomerAccount, UUID(str(account_id))).party_id
    with cast.acting(*DESK) as ctx:
        make(
            ctx,
            held,
            f"{key}:identity",
            "identity",
            "party_identity",
            given={"party_id": str(party), "website": ""},
        )
    record = held.ids["identity"]
    with cast.acting(*DESK) as ctx:
        act(
            ctx,
            held,
            f"{key}:consent",
            "identity",
            "party_identity",
            "consent",
            values={"how": "Signed form"},
        )
    # nothing to ask yet: no number is set
    with cast.acting(*ADMIN) as ctx, pytest.raises(ActionRefused) as refused:
        act(ctx, held, f"{key}:early", "identity", "party_identity", "check")
    assert refused.value.reason == "party.identity.not_asked"

    item = kind("party_identity")
    with cast.acting(*DESK) as ctx:
        version = item.kind.declared.spec.version.read(ctx, record)
        assert write_secret(
            ctx, item, record, "identity_number_secret_sealed", NUMBER, version
        )
    with cast.acting(*DESK) as ctx:
        assert "check" not in pressable(ctx, "party_identity", record)
    return record


@pytest.mark.journey("J16")
def test_an_identity_is_checked(cast: Cast, app_key: None, own_address: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    surname = f"Checked {held.run[:8]}"
    record = _asked(cast, held, key, surname)
    with (
        identity_provider(
            cast, {NUMBER: {"firstname": "Made-up", "surname": "Somebody Else"}}
        ) as turn,
        browsers(cast) as another,
    ):
        with cast.acting(*ADMIN) as ctx:
            act(ctx, held, f"{key}:check", "identity", "party_identity", "check")
        turn()
        office = another()
        signs_in(cast, held, office, "office admin", "admin")
        address = f"/admin/records/party_identity/{record}"
        page = office.open(address)
        assert said(page, "Does not match")
        assert NUMBER not in page.text, "the hidden number is drawn"
        with cast.acting(*ADMIN) as ctx:
            act(
                ctx,
                held,
                f"{key}:accept",
                "identity",
                "party_identity",
                "accept_difference",
                values={"why": "Married name, seen on the certificate"},
            )
        assert said(office.open(address), "Accepted by a person")


@pytest.mark.journey("J16")
def test_an_identity_that_matches(cast: Cast, app_key: None, own_address: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    surname = f"Checked {held.run[:8]}"
    record = _asked(cast, held, key, surname)
    with (
        identity_provider(
            cast, {NUMBER: {"firstname": "Made-up", "surname": surname}}
        ) as turn,
        browsers(cast) as another,
    ):
        with cast.acting(*ADMIN) as ctx:
            act(ctx, held, f"{key}:check", "identity", "party_identity", "check")
        turn()
        office = another()
        signs_in(cast, held, office, "office admin", "admin")
        page = office.open(f"/admin/records/party_identity/{record}")
        assert said(page, "Matches")
        assert not said(page, "Does not match")
        assert NUMBER not in page.text, "the hidden number is drawn"
        # the button is drawn whatever the answer: pressing it is refused
        with cast.acting(*ADMIN) as ctx, pytest.raises(ActionRefused) as refused:
            act(
                ctx,
                held,
                f"{key}:accept",
                "identity",
                "party_identity",
                "accept_difference",
                values={"why": "Nothing differs"},
            )
        assert refused.value.reason == "party.identity.nothing_to_accept"
