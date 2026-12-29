"""Who is not let in: somebody whose vendor's person doesn't show the portal or
has ended, and by nobody without the right; a contact that ends takes the
vendor's person with it; a question taken back, or answered after the place was
taken, opens nothing; a vendor switched off is let in no more; a merge does not
take a vendor's person away. Written new, not run.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.doctype_resource import save
from dotmac_kernel.identity_admin import lock_parties, set_party_active
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.lists import PORTAL_OPEN, ActionRefused
from dotmac_kernel.record_actions import taking
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party import directory
from dotmac_party.contracts import PartyStillHeld
from dotmac_party.lists import WAYS, WAYS_READ
from dotmac_party.models import CompanyContact, PartyContactPoint
from dotmac_procurement.models import BidSubmission, SourcingInvitation, VendorPerson
from sqlalchemy import select

from tests.scenarios.browser import browsers, said
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast, seen, sees
from tests.scenarios.portal_link import (
    CHOOSE,
    INSTALLER_LOGIN,
    PASSWORD,
    app_address,
    chooses,
    confirms,
    letter,
    opens_question,
    second_step,
)
from tests.scenarios.portal_open import switches
from tests.scenarios.second_step import own_code
from tests.scenarios.test_contractor_quote import _lets_in

_BUYER = ("buyer", "purchasing")
_LINK = r"/link#([A-Za-z0-9_-]{20,})"
__all__ = ["app_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _vendors_person(cast: Cast, held: Held, portal: str) -> UUID:
    """A firm, its contact and that contact as its vendor's person."""
    key = f"walk:{held.run}"
    with cast.acting("payables", "payables_clerk") as ctx:
        make(
            ctx,
            held,
            f"{key}:supplier",
            "supplier",
            "supplier",
            given={"name": f"Made-up Ducts {held.run[:8]}", "payment_days": "30"},
        )
        firm = str(
            ctx.db.get(kind("supplier").model, UUID(held.ids["supplier"])).supplier
        )
    with cast.acting(*_BUYER) as ctx:
        make(
            ctx,
            held,
            f"{key}:contact",
            "contact",
            "company_contact",
            given={
                "company_party_id": firm,
                "first_name": "Emeka",
                "last_name": held.run,
                "email": f"refused-{held.run[:8]}@example.test",
            },
        )
        rep = ctx.db.get(CompanyContact, UUID(held.ids["contact"])).person_party_id
    with cast.acting(*_BUYER) as ctx:
        make(
            ctx,
            held,
            f"{key}:person",
            "person",
            "vendor_person",
            given={"person_id": str(rep), "supplier_id": firm, "portal": portal},
        )
    return UUID(held.ids["person"])


def _address(held: Held) -> str:
    return f"refused-{held.run[:8]}@example.test"


def _invite(
    cast: Cast, held: Held, who: tuple[str, str], row: UUID, at: str, code: str = ""
) -> str:
    """The press; gives the reference the page showed. ``code``: the presser's
    own, which the press asks of whoever holds the right."""
    with cast.acting(*who) as ctx, taking() as shown:
        carry_out(
            ctx,
            VendorPerson,
            "invite_to_portal",
            row,
            key=f"walk:{held.run}:{at}",
            values={"email": _address(held)},
            own_code=code,
        )
    (reference,) = shown
    return str(reference.value)


@pytest.mark.journey("J47")
def test_who_is_not_invited(cast: Cast) -> None:
    held = Held()
    row = _vendors_person(cast, held, "false")
    with pytest.raises(ActionForbidden):
        _invite(cast, held, ("payables", "payables_clerk"), row, "no-right")
    with pytest.raises(ActionRefused) as told:
        _invite(cast, held, _BUYER, row, "not-shown", own_code(cast, _BUYER))
    assert "see it in the portal" in told.value.word.default
    # one that was shown, then ended: the refusal is the ending's
    other = Held()
    shown = _vendors_person(cast, other, "true")
    with cast.acting(*_BUYER) as ctx:
        carry_out(ctx, VendorPerson, "end", shown, key=f"walk:{other.run}:end")
    with pytest.raises(ActionRefused) as told:
        _invite(cast, other, _BUYER, shown, "ended", own_code(cast, _BUYER))
    assert "see it in the portal" in told.value.word.default


@pytest.mark.journey("J47")
def test_a_contact_that_ends_takes_the_vendors_person(cast: Cast) -> None:
    held = Held()
    row = _vendors_person(cast, held, "true")
    contact = held.ids["contact"]
    with cast.acting(*_BUYER) as ctx:
        item = kind("company_contact")
        seen = item.kind.declared.spec.version.read(ctx, contact)
        save(
            ctx,
            item,
            contact,
            {"active": ""},
            {},
            seen,
            key=f"walk:{held.run}:contact-end",
        )
    with cast.acting(*_BUYER) as ctx:
        ended = ctx.db.get(VendorPerson, row, populate_existing=True)
        assert ended.status == "ended", ended.status


def _end_contact(cast: Cast, held: Held, contact: str) -> None:
    with cast.acting(*_BUYER) as ctx:
        item = kind("company_contact")
        seen = item.kind.declared.spec.version.read(ctx, contact)
        save(
            ctx,
            item,
            contact,
            {"active": ""},
            {},
            seen,
            key=f"walk:{held.run}:end:{contact}",
        )


@pytest.mark.journey("J47")
def test_one_of_two_contact_rows_takes_nothing(cast: Cast) -> None:
    held = Held()
    row = _vendors_person(cast, held, "true")
    with cast.acting(*_BUYER) as ctx:
        vendors = ctx.db.get(VendorPerson, row)
        second = make(
            ctx,
            held,
            f"walk:{held.run}:second",
            "second",
            "company_contact",
            given={
                "company_party_id": str(vendors.supplier_id),
                "existing_person": str(vendors.person_id),
            },
        )
    for contact, then in ((held.ids["contact"], "active"), (second, "ended")):
        _end_contact(cast, held, contact)
        with cast.acting(*_BUYER) as ctx:
            found = ctx.db.get(VendorPerson, row, populate_existing=True)
            assert found.status == then, (contact, found.status)


def _asked(cast: Cast, held: Held) -> UUID:
    """A vendor's person who is to see the portal; suppliers see it."""
    switches(cast, PORTAL_OPEN["installer"], True)
    row = _vendors_person(cast, held, "true")
    cast.suppliers_see()
    return row


def _person(cast: Cast, row: UUID) -> UUID:
    with cast.staff("setup", frozenset()) as ctx:
        return ctx.db.get(VendorPerson, row).person_id


@pytest.mark.journey("J47")
def test_a_question_taken_back_answers_like_an_unknown_link(
    cast: Cast, database: dict[str, str], app_address: None
) -> None:
    held = Held()
    row = _asked(cast, held)
    code = own_code(cast, _BUYER)
    with browsers(cast) as another, mail_server(cast, database) as mail:
        _invite(cast, held, _BUYER, row, "invite", code)
        token = letter(mail, _address(held), _LINK)
        with cast.acting(*_BUYER) as ctx:
            carry_out(
                ctx,
                VendorPerson,
                "take_back_question",
                row,
                key=f"walk:{held.run}:take-back",
            )
        for sent in (token, "x" * len(token)):
            browser = another()
            page = browser.send(browser.open("/link"), "/link/send", token=sent)
            assert page.status_code == 200
            assert said(page, "If this link still works, a code is on its way.")
        arrived = [one for one in mail.deliver() if one.address == _address(held)]
        assert not arrived, "a code for a question that was taken back"
        assert not _lets_in(cast, _person(cast, row))


@pytest.mark.journey("J47")
@pytest.mark.parametrize("meanwhile", ["ended", "unticked"])
def test_a_yes_after_the_place_was_taken_opens_nothing(
    cast: Cast, database: dict[str, str], app_address: None, meanwhile: str
) -> None:
    held = Held()
    row = _asked(cast, held)
    code = own_code(cast, _BUYER)
    with browsers(cast) as another, mail_server(cast, database) as mail:
        number = _invite(cast, held, _BUYER, row, "invite", code)
        theirs = another()
        question = opens_question(theirs, mail, _address(held), number)
        with cast.acting(*_BUYER) as ctx:
            if meanwhile == "ended":
                carry_out(
                    ctx, VendorPerson, "end", row, key=f"walk:{held.run}:meanwhile"
                )
            else:
                item = kind("vendor_person")
                seen = item.kind.declared.spec.version.read(ctx, str(row))
                save(
                    ctx,
                    item,
                    str(row),
                    {"portal": "false"},
                    {},
                    seen,
                    key=f"walk:{held.run}:meanwhile",
                )
        theirs.send(question, "/link/act", token="", answer="yes")
        assert not _lets_in(cast, _person(cast, row)), "the yes let them in"
        arrived = [
            one
            for one in mail.deliver()
            if one.address == _address(held) and re.search(CHOOSE, one.text)
        ]
        assert not arrived, "a link to choose a password was sent"


def test_a_vendor_switched_off_is_let_in_no_more(
    cast: Cast, database: dict[str, str], app_address: None
) -> None:
    """No journey mark: no page switches off a company a supplier record holds,
    so the walk does it at the owner's function, past the pages."""
    held = Held()
    row = _asked(cast, held)
    code = own_code(cast, _BUYER)
    with browsers(cast) as another, mail_server(cast, database) as mail:
        number = _invite(cast, held, _BUYER, row, "invite", code)
        confirms(another(), mail, _address(held), number)
        link = letter(mail, _address(held), CHOOSE)
        assert chooses(another(), link, PASSWORD, login=INSTALLER_LOGIN) == 303
        theirs = another()
        second_step(theirs, mail, _address(held))
        theirs.open("/installer/account")
        person = _person(cast, row)
        assert _lets_in(cast, person)

        with cast.staff("setup", frozenset()) as ctx:
            firm = ctx.db.get(VendorPerson, row).supplier_id
            lock_parties(ctx.db, tenant_id=ctx.tenant_id, party_ids=(firm,))
            set_party_active(
                ctx.db, tenant_id=ctx.tenant_id, party_id=firm, active=False
            )

        page = theirs.client.get("/installer/account")
        assert page.status_code != 200, "a page for a vendor switched off"
        assert not _lets_in(cast, person)
        with pytest.raises(ActionRefused) as told:
            _invite(cast, held, _BUYER, row, "again", own_code(cast, _BUYER))
        assert "see it in the portal" in told.value.word.default


@pytest.mark.journey("J47")
def test_a_merge_does_not_take_away_a_vendors_person(cast: Cast) -> None:
    held = Held()
    row = _vendors_person(cast, held, "true")
    with cast.acting(*_BUYER) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:other",
            "other",
            "company_contact",
            given={
                "company_party_id": str(ctx.db.get(VendorPerson, row).supplier_id),
                "first_name": "Chidi",
                "last_name": held.run,
                "email": f"other-{held.run[:8]}@example.test",
            },
        )
        keep = ctx.db.get(CompanyContact, UUID(held.ids["other"])).person_party_id
    drop = _person(cast, row)
    with (
        cast.acting("administrator", "admin") as ctx,
        pytest.raises(PartyStillHeld) as told,
    ):
        directory.merge(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=ctx.can,
            actor=ctx.actor.id,
            keep_id=keep,
            drop_id=drop,
            reason="made twice",
        )
    assert "place at a supplier" in str(told.value)
    with cast.staff("setup", frozenset()) as ctx:
        kept = ctx.db.get(VendorPerson, row)
        assert (kept.person_id, kept.status) == (drop, "active")


@pytest.mark.journey("J47")
def test_a_no_answer_opens_nothing(
    cast: Cast, database: dict[str, str], app_address: None
) -> None:
    held = Held()
    row = _asked(cast, held)
    code = own_code(cast, _BUYER)
    with browsers(cast) as another, mail_server(cast, database) as mail:
        number = _invite(cast, held, _BUYER, row, "invite", code)
        theirs = another()
        question = opens_question(theirs, mail, _address(held), number)
        answered = theirs.send(question, "/link/act", token="", answer="no")
        assert said(answered, "Nothing was changed. Thank you.")
        assert not _lets_in(cast, _person(cast, row)), "a no let them in"
        arrived = [
            one
            for one in mail.deliver()
            if one.address == _address(held) and re.search(CHOOSE, one.text)
        ]
        assert not arrived, "a link to choose a password was sent"


@pytest.mark.journey("J47")
def test_the_payables_clerk_reads_the_vendors_phones(cast: Cast) -> None:
    """Changing a contact's phone opens reading it (access L1)."""
    held = Held()
    key = f"walk:{held.run}"
    phone = f"+999{int(held.run[:8], 16) % 10**9:09d}"
    theirs = f"+998{int(held.run[:8], 16) % 10**9:09d}"
    with cast.acting("payables", "payables_clerk") as ctx:
        make(
            ctx,
            held,
            f"{key}:supplier",
            "supplier",
            "supplier",
            given={
                "name": f"Made-up Poles {held.run[:8]}",
                "phone": phone,
                "payment_days": "30",
            },
        )
        firm = ctx.db.get(kind("supplier").model, UUID(held.ids["supplier"])).supplier
    with cast.acting(*_BUYER) as ctx:
        make(
            ctx,
            held,
            f"{key}:contact",
            "contact",
            "company_contact",
            given={
                "company_party_id": str(firm),
                "first_name": "Bisi",
                "last_name": held.run,
                "phone": theirs,
            },
        )
        rep = ctx.db.get(CompanyContact, UUID(held.ids["contact"])).person_party_id
    with cast.acting("payables", "payables_clerk") as ctx:
        points = ctx.db.scalars(
            select(PartyContactPoint.id).where(
                PartyContactPoint.tenant_id == ctx.tenant_id,
                PartyContactPoint.party_id.in_((firm, rep)),
                PartyContactPoint.channel_type == "phone",
            )
        ).all()
        assert len(points) == 2
        assert ctx.can(WAYS_READ), "the clerk may not read phones at all"
        ids = [str(point) for point in points]
        found = WAYS.declared.spec.reader.records(ctx, ids)
        assert sorted(found) == sorted(ids), "a phone of their vendor is not read"


def _vendor(cast: Cast, held: Held, tag: str) -> tuple[str, UUID]:
    """A firm and its person who sees the portal and may quote."""
    key = f"walk:{held.run}:{tag}"
    with cast.acting("payables", "payables_clerk") as ctx:
        make(
            ctx,
            held,
            f"{key}:supplier",
            f"{tag}-supplier",
            "supplier",
            given={"name": f"Made-up {tag} {held.run[:8]}", "payment_days": "30"},
        )
        found = ctx.db.get(
            kind("supplier").model, UUID(held.ids[f"{tag}-supplier"])
        ).supplier
    with cast.acting(*_BUYER) as ctx:
        make(
            ctx,
            held,
            f"{key}:contact",
            f"{tag}-contact",
            "company_contact",
            given={
                "company_party_id": str(found),
                "first_name": tag,
                "last_name": held.run,
                "email": f"{tag}-{held.run[:8]}@example.test",
            },
        )
        rep = ctx.db.get(
            CompanyContact, UUID(held.ids[f"{tag}-contact"])
        ).person_party_id
    with cast.acting(*_BUYER) as ctx:
        make(
            ctx,
            held,
            f"{key}:person",
            f"{tag}-person",
            "vendor_person",
            given={
                "person_id": str(rep),
                "supplier_id": str(found),
                "portal": "true",
                "may_quote": "true",
            },
        )
    return str(found), rep


@pytest.mark.journey("J47")
def test_two_vendors_each_see_only_their_own_quote(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    vendors = {tag: _vendor(cast, held, tag) for tag in ("first", "second")}
    cast.suppliers_see()
    with cast.acting(*_BUYER) as ctx:
        make(
            ctx,
            held,
            f"{key}:request",
            "request",
            "quote_request",
            given={
                "title": "Set the made-up poles",
                "opens_at": ctx.now.isoformat(),
                "closes_at": (ctx.now + timedelta(hours=1)).isoformat(),
                "currency_code": "NGN",
                "source_requisition_id": "",
                "project_id": "",
            },
        )
        make(
            ctx,
            held,
            f"{key}:line",
            "line",
            "quote_request_line",
            given={
                "event_id": held.ids["request"],
                "description": "Set the made-up poles",
                "quantity": "1",
                "unit": "job",
                "item_id": "",
                "asset_category_id": "",
            },
        )
        for tag, (firm, _) in vendors.items():
            make(
                ctx,
                held,
                f"{key}:ask:{tag}",
                f"{tag}-ask",
                "quote_invitation",
                given={"event_id": held.ids["request"], "supplier_party_id": firm},
            )
    with cast.acting(*_BUYER) as ctx:
        act(ctx, held, f"{key}:publish", "request", "quote_request", "publish")
    quotes: dict[str, UUID] = {}
    for tag, (firm, rep) in vendors.items():
        with cast.outside("installer", rep) as ctx:
            carry_out(
                ctx,
                SourcingInvitation,
                "start_quote",
                UUID(held.ids[f"{tag}-ask"]),
                key=f"{key}:start:{tag}",
            )
        with cast.outside("installer", rep) as ctx:
            quotes[tag] = ctx.db.scalars(
                select(BidSubmission.id).where(
                    BidSubmission.tenant_id == ctx.tenant_id,
                    BidSubmission.supplier_party_id == UUID(firm),
                )
            ).one()
    for tag, other in (("first", "second"), ("second", "first")):
        with cast.outside("installer", vendors[tag][1]) as ctx:
            sees(ctx, "vendor_quote", quotes[tag])
            sees(ctx, "quote_invitation", held.ids[f"{tag}-ask"])
            assert seen(ctx, "vendor_quote", quotes[other]) is None, "another's quote"
            assert seen(ctx, "quote_invitation", held.ids[f"{other}-ask"]) is None
