# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""A wrong change-list connection can be retired (D-1154). Records of a change
list don't hold it; any other notice not applied still does."""

from __future__ import annotations

import pytest
from dotmac_integration.execution import receive_verified

from tests.test_integration_connection_page_pg import (  # noqa: F401
    Env,
    _add,
    composed,
    env,
    other_app,
    urls,
)


@pytest.mark.parametrize(
    ("event_type", "status"),
    [("app.feed.record", 303), ("payment.received", 200)],
    ids=["a change list's record", "another notice"],
)
def test_what_holds_a_connection_from_retiring(
    env: Env, event_type: str, status: int
) -> None:
    connection_id = _add(env)
    tenant = env.people["admin"][0]
    ((binding_id,),) = env.rows(
        "SELECT id FROM mod_intg.tenant_capability_bindings "
        "WHERE installation_id = :i AND capability_id = 'app.feed.changes.v1'",
        i=connection_id,
    )
    with env.session(tenant) as db:
        receive_verified(
            db,
            installation_id=connection_id,
            capability_binding_id=binding_id,
            provider_event_id="made-up:1",
            event_type=event_type,
            payload={},
            tenant_id=tenant,
        )

    response = env.post(
        "admin", f"/connections/{connection_id}/retire", {"for_good": "on"}
    )

    assert response.status_code == status, response.text
    if status == 200:
        assert "notices received and not applied" in response.text
