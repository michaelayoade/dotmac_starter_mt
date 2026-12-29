"""Keys for outside callers: an administrator makes one on their own code, the
outside program is known by it with those rights only, and it is renewed and
taken back. Written new, not run.

| Step | Code |
|---|---|
| own code, then make; never a right one lacks | confirm_self, make_key |
| the outside call | machine_auth.authenticate_machine |
| renew, the old one for the set hours | people.renew_key |
| take back | people.revoke_key |

Stand-in: the installation's secret for hashing keys.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel import machine_auth
from dotmac_kernel.confirm_self import confirm_self
from dotmac_kernel.exceptions import BadRequestError, ConflictError, UnauthorizedError
from dotmac_kernel.machine_models import MachineCredential
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_staff_workspace.access import people
from sqlalchemy import select

from tests.scenarios.access import ADMIN, acting_party, next_code, own_second_step
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast

READS = "access_admin.users.read"
NOT_THEIRS = "procurement.purchase_order.approve"
SECOND = ("second administrator", "admin")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture(autouse=True)
def key_secret() -> Iterator[None]:
    held = machine_auth.get_secret

    def secret(name: str) -> str | None:
        if name == machine_auth.MACHINE_KEY_SECRET_NAME:
            return "made-up-key-hashing-secret"
        return held(name)

    with planted(machine_auth, "get_secret", secret):
        yield


@pytest.mark.journey("J72")
def test_an_outside_program_gets_a_key(cast: Cast) -> None:
    held = Held()
    name = f"Outside reader {held.run[:8]}"
    first_secret = own_second_step(cast, *ADMIN)
    second_secret = own_second_step(cast, *SECOND)

    for wrong in (
        {"codes": [NOT_THEIRS], "days": 30, "refusal": ConflictError},
        {"codes": [READS], "days": 100000, "refusal": BadRequestError},
    ):
        with pytest.raises(wrong["refusal"]), cast.acting(*ADMIN) as ctx:
            tenant, admin = acting_party(ctx)
            people.make_key(
                ctx.db,
                tenant,
                admin,
                name=name,
                codes=wrong["codes"],
                days=wrong["days"],
            )
    with cast.acting(*ADMIN) as ctx:
        tenant, admin = acting_party(ctx)
        said = next_code(first_secret, ctx)
        confirm_self(ctx.tenant_id, ctx.actor_id, said)
        raw = people.make_key(ctx.db, tenant, admin, name=name, codes=[READS], days=30)

    def called(key: str) -> object:
        with cast.staff("the outside program", frozenset()) as ctx:
            return machine_auth.authenticate_machine(ctx.db, key)

    def key_id() -> object:
        with cast.acting(*ADMIN) as ctx:
            return ctx.db.scalars(
                select(MachineCredential.id).where(
                    MachineCredential.tenant_id == ctx.tenant_id,
                    MachineCredential.label == name,
                )
            ).one()

    caller = called(raw)
    assert caller.has_scope(READS)
    assert not caller.has_scope(NOT_THEIRS), "the key does more than it was given"

    old = key_id()
    with cast.acting(*SECOND) as ctx:
        tenant, admin = acting_party(ctx)
        said = next_code(second_secret, ctx)
        confirm_self(ctx.tenant_id, ctx.actor_id, said)
        renewed = people.renew_key(ctx.db, tenant, admin, old)
    assert called(renewed).has_scope(READS)
    assert called(raw).has_scope(READS), "the old key stopped before its hours"

    for ended in (old, key_id()):
        with cast.acting(*ADMIN) as ctx:
            tenant, admin = acting_party(ctx)
            people.revoke_key(ctx.db, tenant, admin, ended)
    for key in (raw, renewed):
        with pytest.raises(UnauthorizedError):
            called(key)
