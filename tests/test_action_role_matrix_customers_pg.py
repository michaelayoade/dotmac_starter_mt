"""Every customer action, as every role, with valid values (see tests/action_matrix)."""

from __future__ import annotations

from dataclasses import replace

from dotmac_customers import commands
from dotmac_customers.contracts import OpenPersonAccount
from dotmac_customers.lists import LIST_SPEC
from dotmac_customers.manifest import module
from dotmac_customers.models import CUSTOMER_STEPS
from dotmac_kernel.cache import TenantScope

from tests.action_matrix import ROLES, role_permissions, run_matrix
from tests.test_customers_isolation import migrated_customers  # noqa: F401
from tests.test_customers_list_pg import World, world  # noqa: F401

STAFF = frozenset({"agent", "supervisor", "admin"})
LEADS = frozenset({"supervisor", "admin"})
#: Written from the manifest: manage = "Open customers and change their name,
#: profile and status" (supervisor, admin); read is for every staff role.
_STEPS = tuple(step.code for step in CUSTOMER_STEPS)
EXPECTED = {code: LEADS for code in (*_STEPS, "edit", "create")}
SAMPLES = {
    **{s.code: ({"why": "matrix"} if s.reason else {}) for s in CUSTOMER_STEPS},
    "edit": {"display_name": "Matrix Person", "segment": "", "notes": "kept"},
    "create": {
        "kind": "person",
        "first_name": "Matrix",
        "last_name": "New",
        "category": "residential",
        "confirmed_new": "1",
    },
}
#: How a new account is brought to a status each step starts from.
_WAY = {
    "restore": ("suspend",),
    "unblock": ("block",),
    "reopen": ("close",),
}


def _bring(session, scope, actor, account_id, code: str) -> None:
    for step in _WAY.get(code, ()):
        commands.act_on_customer(
            session,
            scope=scope,
            actor_party_id=actor,
            account_id=account_id,
            step=step,
            reason="matrix",
        )


def test_every_action_as_every_role_with_valid_values(world: World) -> None:  # noqa: F811
    session = world.session("a")
    count = iter(range(10_000))
    scope = TenantScope(world.tenants["a"])
    actor = world.actors["a"].id

    def prepare(code: str, ctx):
        made = commands.open_customer(
            session,
            scope=scope,
            actor_party_id=actor,
            command=OpenPersonAccount(f"mx{next(count)}", "Person", None, None),
        )
        _bring(session, scope, actor, made.account.id, code)
        session.commit()
        record_id = str(made.account.id)
        record = LIST_SPEC.reader.records(ctx, [record_id])[record_id]
        return record_id, record["version"]

    seen = run_matrix(
        spec=LIST_SPEC,
        module=module,
        expected=EXPECTED,
        samples=SAMPLES,
        make_ctx=lambda perms: replace(world.ctx(session, "a"), permissions=perms),
        prepare=prepare,
        commit=session.commit,
    )
    assert len(seen) == len(LIST_SPEC.actions) * len(ROLES)
    assert ("edit", "agent", False) in seen and ("edit", "supervisor", True) in seen
    assert role_permissions(module)["agent"] == frozenset({"customers.read"})
    session.close()


def test_every_bulk_action_as_every_role_matches_the_single_one(world: World) -> None:  # noqa: F811
    from tests.action_matrix import run_bulk_matrix

    session = world.session("a")
    count = iter(range(10_000))
    scope = TenantScope(world.tenants["a"])
    actor = world.actors["a"].id

    def prepare(code: str, ctx):
        made = commands.open_customer(
            session,
            scope=scope,
            actor_party_id=actor,
            command=OpenPersonAccount(f"mb{next(count)}", "Person", None, None),
        )
        _bring(session, scope, actor, made.account.id, code)
        session.commit()
        record_id = str(made.account.id)
        record = LIST_SPEC.reader.records(ctx, [record_id])[record_id]
        return record_id, record["version"]

    seen = run_bulk_matrix(
        spec=LIST_SPEC,
        module=module,
        expected=EXPECTED,
        samples=SAMPLES,
        make_ctx=lambda perms: replace(world.ctx(session, "a"), permissions=perms),
        prepare=prepare,
        commit=session.commit,
    )
    assert {c for c, _, _ in seen} == {a.code for a in LIST_SPEC.actions if a.bulk}
    assert ("activate", "agent", False) in seen
    session.close()
