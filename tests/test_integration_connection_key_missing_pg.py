# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""A connection to another application saved before that application's key is
there: two applications that read each other have to start somewhere.
"""

from __future__ import annotations

import uuid

import pytest
from dotmac_connector_smtp.plugin import SmtpConnector
from dotmac_integration import ConnectorRegistry, connections

from tests.test_integration_connection_page_pg import (  # noqa: F401
    PASSWORD,
    Env,
    _add,
    _form,
    _OtherApp,
    _state,
    _work,
    composed,
    env,
    other_app,
    urls,
)


def _ask(env: Env, path: str) -> None:
    response = env.post("admin", f"{path}/test", {"activate": "on"})
    assert response.status_code == 303, response.text


def test_it_is_saved_without_its_key_and_stays_off(env: Env) -> None:
    connection_id = _add(env, p_app_feed_key="")
    path = f"/connections/{connection_id}"

    page = env.client("admin").get(path).text
    assert "Key missing" in page
    assert "Key missing" in env.client("admin").get("/connections").text
    ((_, details),) = env.audit(
        env.people["admin"][0], "integration.connection.created"
    )
    assert details["password_entered"] is False

    _ask(env, path)
    _work(env)
    state, status, errors = _state(env, connection_id)
    assert state != "enabled"
    assert (status, errors) == ("invalid", ["key_missing"])
    assert _OtherApp.asked == []


def test_a_wrong_address_is_corrected_before_the_key_is_there(env: Env) -> None:
    connection_id = _add(env, p_app_feed_key="", c_address="localhost")
    path = f"/connections/{connection_id}"

    response = env.post("admin", path, _form(p_app_feed_key=""))

    assert response.status_code == 303, response.text
    ((count,),) = env.rows(
        "SELECT count(*) FROM mod_intg.tenant_connector_installations "
        "WHERE tenant_id = :t",
        t=env.people["admin"][0],
    )
    assert count == 1


def test_the_key_entered_later_is_stored_and_cannot_be_emptied(env: Env) -> None:
    connection_id = _add(env, p_app_feed_key="")
    path = f"/connections/{connection_id}"
    assert env.post("admin", path, _form(p_app_feed_key=PASSWORD)).status_code == 303
    assert "Key missing" not in env.client("admin").get(path).text

    response = env.post("admin", path, _form(p_app_feed_key="", c_address="localhost"))

    assert response.status_code == 200 and "Enter it again" in response.text


def test_another_kind_of_connection_still_needs_its_key(env: Env) -> None:
    tenant, party = env.people["admin"]
    with env.session(tenant) as db:
        with pytest.raises(connections.ConnectionRefused) as refused:
            connections.save(
                db,
                tenant_id=tenant,
                registry=ConnectorRegistry((SmtpConnector(),)),
                connection_id=None,
                connector_key="smtp",
                name=f"Mail {uuid.uuid4().hex[:6]}",
                given={},
                allowed_range="192.0.2.25/32",
                passwords={},
                actor_party_id=party,
            )
    assert refused.value.errors["smtp_password"] == "Required"
