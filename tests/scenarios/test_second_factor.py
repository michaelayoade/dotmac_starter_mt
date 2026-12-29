"""A person sets up the second step with an enrolment code, signs with the
authenticator once per code, uses a recovery code once, and an administrator
resets a lost phone; its pages are walked in test_sign_in_pages. Written new, not
run.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel import second_factor as factor
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E79", "J70")
def test_the_second_step_is_set_up_and_used(cast: Cast) -> None:
    person = cast.person("second signer")
    with cast.staff("administrator", frozenset()) as ctx:
        who = {"tenant_id": ctx.tenant_id, "party_id": person}
        given = factor.issue_ticket(ctx.db, kind=factor.Ticket.ENROLMENT_CODE, **who)
        value = factor.issue_ticket(ctx.db, kind=factor.Ticket.ENROL, **who)
    with cast.staff("administrator", frozenset()) as ctx:
        who = {"tenant_id": ctx.tenant_id, "party_id": person}
        pending = factor.ticket(
            ctx.db,
            tenant_id=ctx.tenant_id,
            value=value,
            kinds=(factor.Ticket.ENROL,),
        )
        assert pending is not None
        secret = factor.enrolment_secret(ctx.db, pending)
        code = factor.totp_code(secret, factor.current_step(ctx.now))
        recovery = factor.confirm_enrolment(
            ctx.db, pending, code=code, enrolment_code=given
        )
        assert isinstance(recovery, list) and recovery, recovery
        assert factor.enrolled(ctx.db, **who)
        assert factor.check(ctx.db, code=code, **who) == factor.Check("refused")
    with cast.staff("administrator", frozenset()) as ctx:
        who = {"tenant_id": ctx.tenant_id, "party_id": person}
        later = factor.totp_code(secret, factor.current_step(ctx.now) + 1)
        assert factor.check(ctx.db, code=later, **who) == factor.Check("totp")
        first = factor.check(ctx.db, code=recovery[0], **who)
        assert first == factor.Check("recovery")
        again = factor.check(ctx.db, code=recovery[0], **who)
        assert again == factor.Check("refused"), "a recovery code worked twice"
        factor.reset(ctx.db, **who)
        assert not factor.enrolled(ctx.db, **who)
