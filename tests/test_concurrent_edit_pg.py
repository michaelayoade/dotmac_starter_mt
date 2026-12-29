"""Two real PostgreSQL sessions editing one record: the second must be told.

A session that already holds a row in its identity map must not compare a stale
copy to the version the person saw. Needs ``TEST_DATABASE_URL`` (skipped
without it).
"""

from __future__ import annotations

import pytest
from dotmac_customers import commands, service
from dotmac_customers.contracts import Conflict
from dotmac_kernel.cache import TenantScope

from tests.test_customers_isolation import migrated_customers  # noqa: F401
from tests.test_customers_screens_pg import _open, env  # noqa: F401


def _edit(session, scope, actor, account, version, **kw):
    values = {"display_name": "Ada Lovelace", "segment": "GOLD", "notes": "n", **kw}
    return commands.edit_customer(
        session,
        scope=scope,
        actor_party_id=actor,
        account_id=account,
        expected_version=version,
        **values,
    )


def test_a_profile_already_loaded_does_not_hide_a_concurrent_edit(env) -> None:  # noqa: F811
    account = _open(env, "a", "Ada", "Lovelace", segment="gold", notes="n")
    scope = TenantScope(env.tenants["a"])
    actor = env.staff["supervisor"][1]
    first, second = env.session("a"), env.session("a")
    try:
        # the first person opens the form: the profile is now in their session
        seen = commands.read_customer_version(first, scope=scope, account_id=account)
        # the page keeps what it loaded (the session only holds objects someone
        # still references)
        held = service.get_profile(first, scope=scope, account_id=account)
        assert held is not None and held.notes == "n"
        # the second person saves a new note and commits
        fresh = commands.read_customer_version(second, scope=scope, account_id=account)
        assert fresh == seen
        _edit(second, scope, actor, account, fresh, notes="changed by the second")
        second.commit()
        # the first person saves with the version they saw: they are told
        with pytest.raises(Conflict, match="stale"):
            _edit(first, scope, actor, account, seen, display_name="Ada Byron")
        first.rollback()
    finally:
        first.close()
        second.close()
    check = env.session("a")
    try:
        stored = commands.read_customer_version(check, scope=scope, account_id=account)
        assert (
            stored != seen
        )  # the second person's note stands, nothing was overwritten
    finally:
        check.close()
