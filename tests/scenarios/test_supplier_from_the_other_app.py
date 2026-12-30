"""A vendor of the other application arrives as an offer and is kept as a
supplier: accepted as a new one, its terms and the tax usually taken, where it
is paid, its tax number and a person to speak to. A second one is the same
company as a supplier already kept and is tied to it, and a later change there
is noted by a person. Nothing is made of an offer by itself. Written new, not
run.

Stand-in: the other application's list, served on this computer to the real
feed connector; the key the connection's secret is sealed with is made up.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel.doctype_resource import save
from dotmac_kernel.lists import SaidRefusal
from dotmac_kernel.testing.kind_conformance import World
from dotmac_payables.records import OfferStanding, SupplierOffer, SupplierTerms
from sqlalchemy import func, select

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.other_app import keeping, sealing
from tests.scenarios.people import Cast, reached_at

_BOSS = ("first administrator", "staff")
_CLERK = ("payables", "payables_clerk")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    with sealing(cast):
        yield made
    made.close()


@pytest.mark.journey("E17")
def test_their_vendor_becomes_our_supplier(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    name = f"Cable Makers {held.run[:8]}"
    with cast.acting(*_BOSS) as ctx:
        open_books(ctx, held, f"{key}:books")
        owed = open_account(ctx, held, "owed", "owed")
        cost = open_account(ctx, held, "expense", "cost")
    _withholding_code(cast, held, f"{key}:tax")

    with keeping(cast, held, "suppliers", "suppliers") as (theirs, read):
        theirs.publish(
            ("v-1", 1, {"name": name, "email": f"sales@{held.run[:8]}.example"})
        )
        read()
        with cast.acting(*_CLERK) as ctx:
            offer = _offer(ctx, "v-1")
            assert offer.standing == OfferStanding.WAITING
            assert _suppliers(ctx) == 0, "an offer became a supplier by itself"
            held.ids["offer"] = str(offer.id)
            act(
                ctx,
                held,
                f"{key}:accept",
                "offer",
                "supplier_offer",
                "take_new",
                values={"payment_days": "30"},
            )
            offer = _offer(ctx, "v-1")
            assert offer.standing == OfferStanding.ACCEPTED
            terms = ctx.db.scalars(
                select(SupplierTerms).where(
                    SupplierTerms.tenant_id == ctx.tenant_id,
                    SupplierTerms.supplier == offer.supplier,
                )
            ).one()
            held.ids["supplier"], company = str(terms.id), str(offer.supplier)

        with cast.acting(*_CLERK) as ctx:
            item = kind("supplier")
            row = held.ids["supplier"]
            save(
                ctx,
                item,
                row,
                {
                    "currency_code": "NGN",
                    "tax_code": held.ids["withholding"],
                    "expense_account": cost,
                    "liability_account": owed,
                },
                {},
                item.kind.declared.spec.version.read(ctx, row),
                key=f"{key}:terms",
            )
            make(
                ctx,
                held,
                f"{key}:bank",
                "bank",
                "supplier_bank_account",
                given={
                    "supplier": company,
                    "account_name": name,
                    "bank_code": "044",
                },
            )

        # the same vendor again under another id of theirs: tied, not made twice
        theirs.publish(("v-2", 1, {"name": name}))
        read()
        with cast.acting(*_CLERK) as ctx:
            held.ids["second"] = str(_offer(ctx, "v-2").id)
        with pytest.raises(SaidRefusal) as refused, cast.acting(*_CLERK) as ctx:
            act(
                ctx,
                held,
                f"{key}:double",
                "second",
                "supplier_offer",
                "take_new",
                values={"payment_days": "30"},
            )
        said = refused.value.word
        assert said is not None
        assert said.default.startswith("A supplier like this already exists")
        with cast.acting(*_CLERK) as ctx:
            act(
                ctx,
                held,
                f"{key}:known",
                "second",
                "supplier_offer",
                "take_known",
                values={"known": held.ids["supplier"]},
            )
            assert _suppliers(ctx) == 1

        theirs.publish(("v-1", 2, {"name": f"{name} Limited"}))
        read()
        with cast.acting(*_CLERK) as ctx:
            assert _offer(ctx, "v-1").standing == OfferStanding.CHANGED
            act(ctx, held, f"{key}:noted", "offer", "supplier_offer", "noted")
            assert _offer(ctx, "v-1").standing == OfferStanding.ACCEPTED

    # the tax number and the person to speak to are the company's own
    with cast.acting(*_CLERK) as ctx:
        make(
            ctx,
            held,
            f"{key}:identity",
            "identity",
            "party_identity",
            given={"party_id": company},
        )
        act(
            ctx,
            held,
            f"{key}:number",
            "identity",
            "party_identity",
            "details",
            values={"tax_no": "0000-made-up"},
        )
        person = cast.person("agent contact")
        reached_at(ctx, person)
        make(
            ctx,
            held,
            f"{key}:contact",
            "contact",
            "company_contact",
            given={
                "company_party_id": company,
                "person_party_id": str(person),
                "role_or_function": "Accounts",
            },
        )


def _withholding_code(cast: Cast, held: Held, key: str) -> None:
    code = held.run[:6].upper()
    with cast.acting("finance", "head_of_finance") as ctx:
        for name, record, given in (
            (
                "authority",
                "tax_authority",
                {"code": f"A{code}", "name": "Made-up office"},
            ),
            (
                "area",
                "tax_jurisdiction",
                {"code": f"J{code}", "name": "Made-up area", "country_code": "NG"},
            ),
            (
                "withholding",
                "tax_code",
                {"code": f"W{code}", "name": "Withheld", "tax_kind_code": "wht"},
            ),
        ):
            if record == "tax_jurisdiction":
                given |= {
                    "authority_id": held.ids["authority"],
                    "currency_code": "NGN",
                }
            if record == "tax_code":
                given |= {"jurisdiction_id": held.ids["area"]}
            make(ctx, held, f"{key}:{name}", name, record, given=given)


def _offer(ctx, other_id: str) -> SupplierOffer:  # type: ignore[no-untyped-def]
    ctx.db.expire_all()
    return ctx.db.scalars(
        select(SupplierOffer).where(
            SupplierOffer.tenant_id == ctx.tenant_id,
            SupplierOffer.other_id == other_id,
        )
    ).one()


def _suppliers(ctx) -> int:  # type: ignore[no-untyped-def]
    return int(
        ctx.db.scalar(
            select(func.count())
            .select_from(SupplierTerms)
            .where(SupplierTerms.tenant_id == ctx.tenant_id)
        )
    )
