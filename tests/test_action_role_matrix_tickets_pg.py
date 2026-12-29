"""The JSON routes of tickets, as every role. The rights of the page's actions are
in tests/unit/test_ticket_page_declaration.py."""

from __future__ import annotations

from dotmac_ticketing.manifest import module as core

from tests.action_matrix import ROLES, role_permissions
from tests.test_ticketing_screens_pg import _staff, subjects  # noqa: F401
from tests.test_ticketing_screens_support import seed_ticket


def test_the_manifest_gives_agents_work_and_not_administer() -> None:
    perms = role_permissions(core)
    assert "ticketing.work" in perms["agent"]
    assert "ticketing.administer" not in perms["agent"]
    assert "ticketing.administer" in perms["supervisor"]
    assert set(ROLES) == {"agent", "supervisor", "admin"}


def test_every_write_route_of_the_api_as_every_role(
    admin_session,
    tenant_a,
    subjects,  # noqa: F811
) -> None:
    """The JSON routes check the same rights as the page: reading and replying are
    for every staff role; moving to Cancelled is for the leads only."""
    from tests.test_ticketing_screens_pg import _bearer, _client

    emails = {r: f"matrix-api-{r}@a.example.com" for r in ROLES}
    ids = {r: _staff(admin_session, tenant_a, emails[r], r) for r in ROLES}
    by = ids["admin"]
    c = _client(tenant_a)
    count = iter(range(10_000))
    results: dict[tuple[str, str], int] = {}
    for role in ROLES:
        hdr = _bearer(c, emails[role])
        results[("list", role)] = c.get("/api/v1/tickets", headers=hdr).status_code

        def fresh(role: str = role):
            t = seed_ticket(
                admin_session, tenant_a, by, f"Api {role}", key=f"mxa-{next(count)}"
            )
            admin_session.commit()
            return t

        t = fresh()
        results[("comment", role)] = c.post(
            f"/api/v1/tickets/{t.id}/comments",
            json={"body": "hello", "is_internal": False},
            headers={**hdr, "Idempotency-Key": f"mxk-{next(count)}"},
        ).status_code
        t = fresh()
        for target in ("resolved", "cancelled"):
            t = fresh()
            results[(target, role)] = c.post(
                f"/api/v1/tickets/{t.id}/transition",
                json={
                    "status": target,
                    "expected_version": 1,
                    "reason": "duplicate" if target == "cancelled" else "",
                },
                headers=hdr,
            ).status_code
    for role in ROLES:
        for name in ("list", "comment", "resolved"):
            assert results[(name, role)] in (200, 201), (name, role, results)
    assert results[("cancelled", "agent")] in (400, 403), results
    for role in ("supervisor", "admin"):
        assert results[("cancelled", role)] == 200, (role, results)
