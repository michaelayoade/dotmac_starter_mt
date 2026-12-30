"""D-1711 and D-1723: a box that names a record, on the roads that are not the
staff page.

A walk and a caller of ``run_action`` pass no register: the application's is
installed where it is put together. The API, a file and a rule ask the person's
read of each installed kind. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from dotmac_customers import points
from dotmac_customers.lists import LIST_SPEC
from dotmac_customers.models import CustomerCategory
from dotmac_kernel import records
from dotmac_kernel.deps import authorize_party, authorized_codes
from dotmac_kernel.doctype_resource import api_context, send
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import FIELD_ERROR_WORDS, FieldErrors, ListContext
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.testing.kind_conformance import World
from dotmac_workflow_runtime import automations

from tests.scenarios.books import open_books
from tests.scenarios.journey import Held, kind
from tests.scenarios.people import Cast
from tests.scenarios.roles import FRONT, PLACES, SETUP
from tests.scenarios.selling import _plan, _tax_code, _terms
from tests.test_every_kind import database, world  # noqa: F401  (fixtures)


@pytest.fixture(scope="module")
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:  # noqa: F811
    made = Cast(world, database)
    made.hired("a clerk", "staff")  # applies the pack: the first administrator
    held = Held()
    for step, run in (
        ("books", open_books),
        ("terms", _terms),
        ("plan", _plan),
        ("tax", _tax_code),
    ):
        with made.staff("setup", SETUP) as ctx:
            run(ctx, held, f"boxes:{step}")
    yield made
    made.close()


def _read(code: str) -> str:
    register = records.installed_record_register()
    assert register is not None, "composing the application installs no register"
    return register.read_permissions()[code]


def _area(ctx: ListContext, key: str) -> str:
    given = {"name": f"Made-up ward {key}", "level": "area"}
    return str(send(ctx, kind("place"), "create", None, given, None, key=key))


def _new_customer(ctx: ListContext, area: str, key: str) -> None:
    """The list's "New customer", with an area, as a caller with no register."""
    values = {
        "kind": "company",
        "category": next(iter(CustomerCategory)).value,
        "name": f"Made-up Traders {key}",
        "email": f"{key}@example.com",
        "address_use": sorted(points.by_code(points.ADDRESS_USES_POINT))[0],
        "address_area": area,
        "address_street": "Made-up Road",
        "address_house_number": "1",
    }
    assert run_action(ctx, LIST_SPEC, "create", "", values, None, key=key).record_id


def _refused(ctx: ListContext, area: str, key: str) -> None:
    with pytest.raises(FieldErrors) as caught:
        _new_customer(ctx, area, key)
    # the word the staff page draws beside the box
    assert caught.value.errors["address_area"].word is FIELD_ERROR_WORDS["not_found"]


def test_the_box_is_answered_by_the_installed_register(cast: Cast) -> None:
    with cast.staff("places", PLACES) as ctx:
        area = _area(ctx, "boxes-may")
    with cast.staff("desk", FRONT | PLACES | {_read("place")}) as ctx:
        _new_customer(ctx, area, "boxes-may-customer")


def test_without_the_right_to_read_the_kind_it_is_not_found(cast: Cast) -> None:
    with cast.staff("places", PLACES) as ctx:
        area = _area(ctx, "boxes-right")
    with cast.staff("desk", (FRONT | PLACES) - {_read("place")}) as ctx:
        _refused(ctx, area, "boxes-right-customer")


def test_another_companys_record_is_not_found(cast: Cast, world: World) -> None:  # noqa: F811
    with world.context(world.other_organisation, PLACES) as ctx:
        theirs = _area(ctx, "boxes-other")
    with cast.staff("desk", FRONT | PLACES | {_read("place")}) as ctx:
        _refused(ctx, theirs, "boxes-other-customer")


def test_with_no_register_installed_the_box_stays_refused(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    with cast.staff("places", PLACES) as ctx:
        area = _area(ctx, "boxes-none")
    rights = FRONT | PLACES | {_read("place")}
    monkeypatch.setattr(records, "_INSTALLED", [])
    with cast.staff("desk", rights) as ctx:
        _refused(ctx, area, "boxes-none-customer")


def test_a_file_and_a_rule_ask_what_the_person_may_read(cast: Cast) -> None:
    """D-1723: the context a file builds for a record also serves its lines. No
    case here loads a whole file with a journal line."""
    admin = cast.person("first administrator")
    bare = cast.person("nobody")
    wanted = (_read("place"), _read("account"))
    item = kind("journal")
    with cast.staff("desk", frozenset()) as signed_in:
        tenant = signed_in.db.get(Tenant, signed_in.tenant_id)
        for person, may in ((admin, True), (bare, False)):
            party = signed_in.db.get(Party, person)
            as_a_file = api_context(signed_in.db, tenant, party, item)
            as_a_rule = automations._context(
                signed_in.db, signed_in.tenant_id, person, item, datetime.now(UTC)
            )
            for code in wanted:
                assert as_a_file.can(code) is may, code
                assert as_a_rule.can(code) is may, code


def test_many_rights_are_decided_as_one_at_a_time(cast: Cast) -> None:
    codes = [_read("place"), _read("account"), _read("party")]
    with cast.staff("desk", frozenset()) as ctx:
        tenant = ctx.db.get(Tenant, ctx.tenant_id)
        for name in ("first administrator", "a clerk", "nobody"):
            party = ctx.db.get(Party, cast.person(name))
            one_at_a_time = {
                code
                for code in codes
                if authorize_party(ctx.db, tenant=tenant, party=party, code=code)
            }
            many = authorized_codes(ctx.db, tenant=tenant, party=party, codes=codes)
            assert many == one_at_a_time, name
