"""One customer pays for another: asked, agreed, stopped and ended by the
page's own actions, and the payer's list follows by its own steps (D-1288).

The switch refuses to be switched on (D-920), so the module's reading of it is
stood in, with the limits of asking; the portal's own switches are switched on as
a person switches them. The last cases are pressed by the two customers
themselves. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from uuid import UUID

import pytest
from dotmac_customers import lists, pays_for
from dotmac_customers.models import CustomerAccount
from dotmac_customers.pays_for import PayingFor, PaysFor
from dotmac_kernel import record_actions
from dotmac_kernel.commands import Key
from dotmac_kernel.doctype_resource import loaded_kinds, shown_resources
from dotmac_kernel.exceptions import ForbiddenError, NotFoundError
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.outside_switches import LISTS_DOMAIN, customer_switches
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast
from tests.scenarios.portal_person import page_of, press, send
from tests.scenarios.roles import SETUP
from tests.scenarios.selling import new_customer

_RIGHTS = frozenset(
    {
        "customers.read",
        "customers.manage",
        pays_for.READ,
        pays_for.CHANGE,
        pays_for.READ_PAYING,
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture(autouse=True)
def switched_on(monkeypatch: pytest.MonkeyPatch) -> None:
    said = {
        pays_for.ASKS_A_DAY.key: 2,
        pays_for.ASKS_WAITING.key: 5,
        pays_for.ASKS_OF_ONE.key: 1,
        pays_for.REST_DAYS.key: 30,
    }
    monkeypatch.setattr(
        pays_for, "resolve", lambda _db, spec, **_: said.get(spec.key, True)
    )


@dataclass
class Two:
    held: Held
    payer: UUID
    customer: UUID
    number: str

    def key(self, step: str) -> str:
        return f"walk:{self.held.run}:{step}"


@pytest.fixture
def two(cast: Cast) -> Two:
    held = Held()
    with cast.staff("desk", _RIGHTS) as ctx:
        payer, customer = (
            new_customer(
                ctx,
                "Walk",
                f"{word} {held.run[:8]}",
                email=f"{word.lower()}-{held.run[:8]}@example.com",
            ).account
            for word in ("Payer", "Paid")
        )
        return Two(held, payer.id, customer.id, str(customer.account_number))


def _new(ctx: Any, two: Two, name: str = "agreement") -> UUID:
    """Staff's New on the agreements page."""
    given = {"payer_id": str(two.payer), "customer_id": str(two.customer)}
    return UUID(make(ctx, two.held, two.key(name), name, "pays_for", given=given))


def _ask(ctx: Any, two: Two, name: str, number: str = "") -> UUID:
    """The payer's ask, typed by staff for them."""
    given = {"payer_id": str(two.payer), "number": number or two.number}
    return UUID(make(ctx, two.held, two.key(name), name, "paying_for", given=given))


def _press(
    ctx: Any, model: type, step: str, record_id: UUID, key: str, **answers: str
) -> None:
    record_actions.carry_out(
        ctx, model, step, record_id, key=Key("form", key), values=answers or None
    )


def _agree(ctx: Any, two: Two, agreement: UUID) -> None:
    _press(ctx, PaysFor, "agree", agreement, two.key("agree"), how="On the phone")


def _theirs(ctx: Any, two: Two) -> list[tuple[str, UUID | None]]:
    """The payer's list: where each stands and its agreement."""
    rows = ctx.db.scalars(
        select(PayingFor)
        .where(PayingFor.payer_id == two.payer)
        .order_by(PayingFor.number)
    )
    return [(str(row.status), row.pays_for_id) for row in rows]


def _status(ctx: Any, model: type, record_id: UUID) -> str:
    return str(ctx.db.get(model, record_id).status)


def test_new_then_agree_then_end(cast: Cast, two: Two) -> None:
    with cast.staff("desk", _RIGHTS) as ctx:
        agreement = _new(ctx, two)
    with cast.staff("desk", _RIGHTS) as ctx:
        _agree(ctx, two, agreement)
    with cast.staff("desk", _RIGHTS) as ctx:
        assert _theirs(ctx, two) == [("agreed", agreement)]
        _press(ctx, PaysFor, "end", agreement, two.key("end"))
    with cast.staff("desk", _RIGHTS) as ctx:
        assert _status(ctx, PaysFor, agreement) == "ended"
        assert _theirs(ctx, two) == [("ended", agreement)]


def test_nobody_presses_the_payers_row_to_agreed(cast: Cast, two: Two) -> None:
    with cast.staff("desk", _RIGHTS) as ctx:
        row = _ask(ctx, two, "ask")
    with cast.staff("desk", _RIGHTS) as ctx:
        offered = [o.code for o in record_actions.offers(ctx, PayingFor, row)]
        assert "agreed" not in offered and "stop" in offered
        with pytest.raises(ForbiddenError, match="Only the system records this"):
            _press(ctx, PayingFor, "agreed", row, two.key("agreed"))


def test_an_ask_is_looked_up_agreed_and_stopped(cast: Cast, two: Two) -> None:
    with cast.staff("desk", _RIGHTS) as ctx:
        row = _ask(ctx, two, "ask")
    with cast.staff("desk", _RIGHTS) as ctx:
        assert pays_for.link_asked(ctx.db, ctx.tenant_id) == 1
        agreement = ctx.db.get(PayingFor, row).pays_for_id
        assert agreement is not None
        _agree(ctx, two, agreement)
    with cast.staff("desk", _RIGHTS) as ctx:
        assert _theirs(ctx, two) == [("agreed", agreement)]
        _press(ctx, PayingFor, "stop", row, two.key("stop"))
    with cast.staff("desk", _RIGHTS) as ctx:
        assert _status(ctx, PaysFor, agreement) == "ended"
        assert _theirs(ctx, two) == [("ended", agreement)]


def test_stop_ends_a_question_nobody_answered(cast: Cast, two: Two) -> None:
    with cast.staff("desk", _RIGHTS) as ctx:
        row = _ask(ctx, two, "ask")
    with cast.staff("desk", _RIGHTS) as ctx:
        pays_for.link_asked(ctx.db, ctx.tenant_id)
        agreement = ctx.db.get(PayingFor, row).pays_for_id
        _press(ctx, PayingFor, "stop", row, two.key("stop"))
    with cast.staff("desk", _RIGHTS) as ctx:
        assert _status(ctx, PaysFor, agreement) == "ended"
        assert _status(ctx, PayingFor, row) == "ended"


def test_the_job_puts_staffs_agreement_on_the_payers_list(cast: Cast, two: Two) -> None:
    with cast.staff("desk", _RIGHTS) as ctx:
        agreement = _new(ctx, two)
    with cast.staff("desk", _RIGHTS) as ctx:
        pays_for.link_asked(ctx.db, ctx.tenant_id)
    with cast.staff("desk", _RIGHTS) as ctx:
        assert _theirs(ctx, two) == [("asked", agreement)]


@pytest.mark.parametrize("refusal", ["refused", "closed"])
def test_a_refusal_tells_the_payer_nothing(cast: Cast, two: Two, refusal: str) -> None:
    # D-1273; D-1325
    with cast.staff("desk", _RIGHTS) as ctx:
        real = _ask(ctx, two, "real")
        unknown = _ask(ctx, two, "unknown", "ZZ9-NOBODY")
    with cast.staff("desk", _RIGHTS) as ctx:
        assert pays_for.link_asked(ctx.db, ctx.tenant_id) == 2
        agreement = ctx.db.get(PayingFor, real).pays_for_id
        if refusal == "refused":
            _press(ctx, PaysFor, "end", agreement, two.key("refuse"))
        else:
            spec = lists.LIST_SPEC
            closed = str(two.customer)
            run_action(
                ctx,
                spec,
                "close",
                closed,
                {"why": "Moved away"},
                spec.version.read(ctx, closed),
                key=two.key("close"),
            )
    with cast.staff("desk", _RIGHTS) as ctx:
        for row in (real, unknown):
            seen = ctx.db.get(PayingFor, row)
            assert (str(seen.status), seen.ends_on, seen.looked) == (
                "asked",
                None,
                True,
            )
        # neither can be asked again while it stands: the same words for both
        for name, number in (("again", two.number), ("other", "ZZ9-NOBODY")):
            with pytest.raises(ActionRefused) as refused:
                _ask(ctx, two, name, number)
            assert refused.value.word == pays_for._ALREADY, refused.value


def test_the_payer_can_not_try_numbers_all_day(cast: Cast, two: Two) -> None:
    for number in ("ZZ1", "ZZ2"):
        with cast.staff("desk", _RIGHTS) as ctx:
            row = _ask(ctx, two, number, number)
        with cast.staff("desk", _RIGHTS) as ctx:
            _press(ctx, PayingFor, "stop", row, two.key(f"stop-{number}"))
    with cast.staff("desk", _RIGHTS) as ctx:
        with pytest.raises(ActionRefused) as refused:
            _ask(ctx, two, "third")
        assert refused.value.word == pays_for._MANY, refused.value


@pytest.mark.parametrize("who", ["payer", "customer"])
def test_closing_either_side_ends_it(cast: Cast, two: Two, who: str) -> None:
    with cast.staff("desk", _RIGHTS) as ctx:
        agreement = _new(ctx, two)
    with cast.staff("desk", _RIGHTS) as ctx:
        _agree(ctx, two, agreement)
    with cast.staff("desk", _RIGHTS) as ctx:
        spec = lists.LIST_SPEC
        closed = str(getattr(two, who))
        seen = spec.version.read(ctx, closed)
        run_action(
            ctx,
            spec,
            "close",
            closed,
            {"why": "Moved away"},
            seen,
            key=two.key("close"),
        )
    with cast.staff("desk", _RIGHTS) as ctx:
        assert _status(ctx, PaysFor, agreement) == "ended"
        assert _theirs(ctx, two) == [("ended", agreement)]


def test_a_closed_payer_has_no_ask_left_open(cast: Cast, two: Two) -> None:
    with cast.staff("desk", _RIGHTS) as ctx:
        row = _ask(ctx, two, "ask", "ZZ9-NOBODY")
    with cast.staff("desk", _RIGHTS) as ctx:
        spec = lists.LIST_SPEC
        seen = spec.version.read(ctx, str(two.payer))
        run_action(
            ctx,
            spec,
            "close",
            str(two.payer),
            {"why": "Moved away"},
            seen,
            key=two.key("close"),
        )
    with cast.staff("desk", _RIGHTS) as ctx:
        assert _status(ctx, PayingFor, row) == "ended"


def test_a_customer_who_did_not_say_yes_is_left_alone_for_a_while(
    cast: Cast, two: Two, monkeypatch: pytest.MonkeyPatch
) -> None:
    # D-1286
    with cast.staff("desk", _RIGHTS) as ctx:
        first = _ask(ctx, two, "first")
    with cast.staff("desk", _RIGHTS) as ctx:
        pays_for.link_asked(ctx.db, ctx.tenant_id)
        _press(ctx, PayingFor, "stop", first, two.key("stop"))
    with cast.staff("desk", _RIGHTS) as ctx:
        again = _ask(ctx, two, "again")
    with cast.staff("desk", _RIGHTS) as ctx:
        pays_for.link_asked(ctx.db, ctx.tenant_id)
    with cast.staff("desk", _RIGHTS) as ctx:
        row = ctx.db.get(PayingFor, again)
        assert row.looked and row.pays_for_id is None
        moment = row.updated_at
    later = date.today() + timedelta(days=40)
    monkeypatch.setattr(pays_for, "company_day", lambda *a: later)
    with cast.staff("desk", _RIGHTS) as ctx:
        pays_for.link_asked(ctx.db, ctx.tenant_id)
    with cast.staff("desk", _RIGHTS) as ctx:
        row = ctx.db.get(PayingFor, again)
        assert row.pays_for_id is not None
        assert str(row.status) == "asked" and row.updated_at == moment


# The two customers themselves, in their portal

_SWITCHES = (
    "Customers agree that another customer pays for them",
    "Customers ask to pay for another customer",
)


def _code(model: type) -> str:
    return next(r.code for r in shown_resources("customer") if r.model is model)


def _open_to_customers(cast: Cast) -> None:
    held = [
        spec
        for spec, _ in customer_switches(tuple(loaded_kinds()))
        if spec.label in _SWITCHES
    ]
    assert len(held) == len(_SWITCHES)
    with cast.staff("setup", SETUP) as ctx:
        for spec in held:
            upsert_by_key(
                ctx.db, LISTS_DOMAIN, spec.key, "true", tenant_id=ctx.tenant_id
            )


def _party(cast: Cast, account: UUID) -> UUID:
    """A customer who is a person signs in as that person."""
    with cast.staff("desk", _RIGHTS) as ctx:
        return ctx.db.get(CustomerAccount, account).party_id


def _asked(cast: Cast, two: Two, number: str) -> UUID:
    """The payer sends the number, and the job looks it up."""
    with cast.outside("customer", _party(cast, two.payer)) as ctx:
        sent = send(ctx, _code(PayingFor), number=number)
        assert sent.status_code == 303, bytes(sent.body).decode()
    with cast.staff("desk", _RIGHTS) as ctx:
        pays_for.link_asked(ctx.db, ctx.tenant_id)
        return ctx.db.scalars(
            select(PayingFor.id).where(
                PayingFor.payer_id == two.payer, PayingFor.number == number
            )
        ).one()


def _stands(cast: Cast, row: UUID) -> tuple[str, str | None]:
    """The payer's row and, where there is one, its agreement."""
    with cast.staff("desk", _RIGHTS) as ctx:
        mine = ctx.db.get(PayingFor, row)
        agreement = mine.pays_for_id and ctx.db.get(PaysFor, mine.pays_for_id)
        return str(mine.status), str(agreement.status) if agreement else None


@pytest.mark.parametrize("ends", ["the customer ends", "the payer stops"])
def test_the_two_customers_do_it_themselves(cast: Cast, two: Two, ends: str) -> None:
    _open_to_customers(cast)
    row = _asked(cast, two, two.number)
    with cast.staff("desk", _RIGHTS) as ctx:
        agreement = ctx.db.get(PayingFor, row).pays_for_id
    assert agreement is not None
    payer, customer = _party(cast, two.payer), _party(cast, two.customer)

    # each side's row is not there for the other
    with cast.outside("customer", payer) as ctx:
        with pytest.raises(NotFoundError):
            page_of(ctx, _code(PaysFor), agreement)
        with pytest.raises(NotFoundError):
            press(ctx, _code(PaysFor), agreement, "agree")
    with cast.outside("customer", customer) as ctx:
        with pytest.raises(NotFoundError):
            page_of(ctx, _code(PayingFor), row)
        with pytest.raises(NotFoundError):
            press(ctx, _code(PayingFor), row, "stop")
    assert _stands(cast, row) == ("asked", "asked")

    with cast.outside("customer", customer) as ctx:
        agreed = press(ctx, _code(PaysFor), agreement, "agree")
        assert agreed.status_code == 303, bytes(agreed.body).decode()
    assert _stands(cast, row) == ("agreed", "agreed")

    if ends == "the customer ends":
        with cast.outside("customer", customer) as ctx:
            done = press(ctx, _code(PaysFor), agreement, "end")
    else:
        with cast.outside("customer", payer) as ctx:
            done = press(ctx, _code(PayingFor), row, "stop")
    assert done.status_code == 303, bytes(done.body).decode()
    assert _stands(cast, row) == ("ended", "ended")


def test_the_payer_takes_an_ask_back(cast: Cast, two: Two) -> None:
    _open_to_customers(cast)
    row = _asked(cast, two, "ZZ9-NOBODY")
    with cast.outside("customer", _party(cast, two.payer)) as ctx:
        done = press(ctx, _code(PayingFor), row, "stop")
        assert done.status_code == 303, bytes(done.body).decode()
    assert _stands(cast, row) == ("ended", None)
