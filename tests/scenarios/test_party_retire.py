"""Retired only when nothing holds them; bringing back opens no sign-in.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.machine_models import MachineCredential
from dotmac_kernel.models import Party
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party import contracts, directory
from dotmac_party.directory import (
    NewCompany,
    NewPerson,
    Reach,
    make_company,
    make_person,
)
from dotmac_payroll.records import Loan

from tests.scenarios.people import Cast


@pytest.fixture(scope="module")
def cast(shared_world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(shared_world, database)
    try:
        yield made
    finally:
        made.close()


def _made(ctx, shape):  # type: ignore[no-untyped-def]
    make = make_company if isinstance(shape, NewCompany) else make_person
    given = "company" if isinstance(shape, NewCompany) else "person"
    return make(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        can=lambda _right: True,
        actor=ctx.actor.id,
        **{given: shape},
    )


def _person(ctx, name: str, *ways: Reach):  # type: ignore[no-untyped-def]
    return _made(ctx, NewPerson(name, uuid4().hex[:8], ways, confirmed_new=True))


def _do(cast: Cast, command, party_id: UUID) -> None:  # type: ignore[no-untyped-def]
    with cast.staff("setup", frozenset()) as ctx:
        command(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=lambda _right: True,
            actor=ctx.actor.id,
            party_id=party_id,
        )


def _active(cast: Cast, party_id: UUID) -> bool:
    with cast.staff("setup", frozenset()) as ctx:
        return ctx.db.get(Party, party_id).is_active


def test_one_with_only_a_phone_and_an_address_is_retired_and_back(
    cast: Cast,
) -> None:
    with cast.staff("setup", frozenset()) as ctx:
        way = Reach("email", f"retire-{uuid4().hex[:8]}@example.com")
        one = _person(ctx, "Unused", way)
    _do(cast, directory.retire, one)
    assert not _active(cast, one)
    _do(cast, directory.bring_back, one)
    assert _active(cast, one)


def test_one_who_signs_in_is_left_to_the_access_page(cast: Cast) -> None:
    somebody = cast.person("second somebody who signs in")
    with cast.staff("setup", frozenset()):
        pass
    with pytest.raises(contracts.PartyRetireRefused) as refused:
        _do(cast, directory.retire, somebody)
    assert refused.value.why == contracts.SIGNS_IN
    assert _active(cast, somebody)


def test_a_merged_one_stays_merged(cast: Cast) -> None:
    with cast.staff("setup", frozenset()) as ctx:
        keep, drop = (_person(ctx, name) for name in ("Kept", "Gone"))
    with cast.staff("setup", frozenset()) as ctx:
        directory.merge(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=lambda _right: True,
            actor=ctx.actor.id,
            keep_id=keep,
            drop_id=drop,
            reason="One person kept twice",
        )
    with pytest.raises(contracts.PartyInvariantError):
        _do(cast, directory.bring_back, drop)


def test_a_key_of_their_own_ends_and_stays_ended(cast: Cast) -> None:
    with cast.staff("setup", frozenset()) as ctx:
        one = _person(ctx, "Key maker")
        key = MachineCredential(
            tenant_id=ctx.tenant_id,
            label=f"walk-{uuid4().hex[:8]}",
            key_hash=uuid4().hex,
            scopes=["party.party.read"],
            source_application="api-key",
            made_by_party_id=one,
        )
        ctx.db.add(key)
        ctx.db.flush()
        made = key.id
    _do(cast, directory.retire, one)
    _do(cast, directory.bring_back, one)
    with cast.staff("setup", frozenset()) as ctx:
        row = ctx.db.get(MachineCredential, made)
        assert row.revoked_at is not None and not row.is_active


def test_a_colleague_with_a_loan_is_not_retired(cast: Cast) -> None:
    with cast.staff("setup", frozenset()) as ctx:
        one = _person(ctx, "Borrower")
        ctx.db.add(
            Loan(
                tenant_id=ctx.tenant_id,
                employee_ref=str(one),
                borrower_party_id=one,
                purpose="Made-up need",
                currency_code="NGN",
                principal=Decimal("100.00"),
                interest="none",
                yearly_percent=Decimal(0),
                months=2,
                first_day=date.today(),
                status="approved",
                made_by=ctx.actor.id,
            )
        )
        ctx.db.flush()
    with pytest.raises(contracts.PartyStillHeld, match="staff loan"):
        _do(cast, directory.retire, one)
