# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""What must not happen through the connection page: a test that outlives what
it tested, a state nobody may leave, a lost change, a key sent somewhere else or
unencrypted, and an error page. PostgreSQL as ``app_user``."""

from __future__ import annotations

import threading
import uuid

import pytest
from dotmac_connector_freeradius.plugin import PLUGIN as RADIUS
from dotmac_connector_oidc.plugin import PLUGIN as OIDC
from dotmac_integration import lifecycle
from dotmac_integration.connector_source import install_connector_source
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_kernel.config import settings

from tests.test_integration_connection_page_pg import (  # noqa: F401
    PASSWORD,
    Env,
    _add,
    _form,
    _new_form,
    _OtherApp,
    _state,
    _work,
    composed,
    env,
    other_app,
    urls,
)

FLOW_FORM = {
    "staff_status__enabled": "on",
    "staff_status__interval_seconds": "60",
    "staff_status__batch_limit": "100",
    "staff_status__max_retry_wait_seconds": "900",
    "staff_status__max_lag_minutes": "15",
}


@pytest.fixture(autouse=True)
def _quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_OtherApp, "asked", [])
    monkeypatch.setattr(_OtherApp, "status", 200)
    monkeypatch.setattr(_OtherApp, "during", None)


def _ask(env: Env, path: str) -> None:
    assert env.post("admin", f"{path}/test", {"activate": "on"}).status_code == 303


def _results(env: Env) -> list[tuple[str, bool]]:
    tested = env.audit(env.people["admin"][0], "integration.connection.tested")
    return [(d["result"], d["turned_on"]) for _, d in tested]


@pytest.mark.parametrize("when", ["waiting", "reading"])
@pytest.mark.parametrize("change", ["pause", "password", "settings"])
def test_a_test_belongs_to_what_it_was_asked_about(
    env: Env, when: str, change: str
) -> None:
    connection_id = _add(env)
    path = f"/connections/{connection_id}"

    def meanwhile() -> None:
        if change == "pause":
            response = env.post("admin", f"{path}/pause")
        elif change == "password":
            form = _form(p_app_feed_key="a-new-made-up-key-5c1e")
            response = env.post("admin", path, form)
        else:
            response = env.post("admin", path, _form(c_timeout_seconds="7"))
        assert response.status_code == 303, response.text

    _ask(env, path)
    if when == "waiting":
        meanwhile()
    else:
        _OtherApp.during = staticmethod(meanwhile)
    _work(env)
    assert _state(env, connection_id)[0] != "enabled"
    assert _results(env) == [("changed_during_test", False)]
    assert _state(env, connection_id)[1] != "valid"
    assert "changed during the test" in env.client("admin").get(path).text
    if when == "waiting":
        assert _OtherApp.asked == []  # the key goes nowhere for a void test


def _force(env: Env, connection_id: uuid.UUID, move) -> None:
    from dotmac_integration import connections

    tenant = env.people["admin"][0]
    with env.session(tenant) as db:
        move(db, connections.get(db, tenant, connection_id), reason="made up")


@pytest.mark.parametrize(
    ("move", "state"),
    [(lifecycle.quarantine, "quarantined"), (lifecycle.retire, "retired")],
)
def test_the_page_brings_nothing_back(env: Env, move, state: str) -> None:
    connection_id = _add(env)
    path = f"/connections/{connection_id}"
    _ask(env, path)
    _force(env, connection_id, move)
    _work(env)  # a test asked for before
    assert _state(env, connection_id)[0] == state
    _OtherApp.asked.clear()
    for target, data in (
        (f"{path}/pause", {}),
        (f"{path}/test", {}),
        (f"{path}/test", {"activate": "on"}),
    ):
        assert env.post("admin", target, data).status_code == 200, target
        assert _state(env, connection_id)[0] == state
    page = env.client("admin").get(path).text
    assert "Test connection" not in page and "Test and turn on" not in page
    assert state.capitalize() in page
    env.post("admin", path, _form(c_timeout_seconds="7"))
    assert _state(env, connection_id)[0] == state
    assert _OtherApp.asked == []


def test_a_stale_page_does_not_overwrite(env: Env) -> None:
    connection_id = _add(env)
    path = f"/connections/{connection_id}"
    opened = env.page("admin", path)
    assert env.post("admin", path, _form(c_timeout_seconds="7")).status_code == 303
    late = env.post("admin", path, _form(c_timeout_seconds="9"), seen=opened)
    assert late.status_code == 200 and "Somebody else changed this" in late.text
    assert 'value="7.0"' in late.text and 'value="9.0"' not in late.text

    flow = f"{path}/flows/staff_status"
    opened = env.page("admin", path)
    first = {**FLOW_FORM, "staff_status__batch_limit": "7"}
    assert env.post("admin", flow, first).status_code == 303
    second = {**FLOW_FORM, "staff_status__batch_limit": "9"}
    late = env.post("admin", flow, second, seen=opened)
    assert late.status_code == 200 and "Somebody else changed this" in late.text
    assert 'value="7"' in late.text


@pytest.mark.parametrize("which", ["connection", "flow", "new"])
def test_two_people_saving_at_once(env: Env, which: str) -> None:
    connection_id = None if which == "new" else _add(env)
    path = f"/connections/{connection_id}"
    seen = {} if which == "new" else env.page("admin", path)
    together = threading.Barrier(2)
    answers: list = []

    def save(value: str) -> None:
        together.wait(10)
        if which == "new":
            answers.append(env.post("admin", "/connections/new", _new_form()))
        elif which == "connection":
            form = _form(c_timeout_seconds=value)
            answers.append(env.post("admin", path, form, seen=seen))
        else:
            form = {**FLOW_FORM, "staff_status__batch_limit": value}
            flow = f"{path}/flows/staff_status"
            answers.append(env.post("admin", flow, form, seen=seen))

    people = [threading.Thread(target=save, args=(v,)) for v in ("7", "9")]
    for person in people:
        person.start()
    for person in people:
        person.join(30)
    assert sorted(answer.status_code for answer in answers) == [200, 303]
    (refused,) = (a.text for a in answers if a.status_code == 200)
    assert "Somebody else changed" in refused or "Already used" in refused


@pytest.mark.parametrize(
    "change",
    [
        {"c_address": "localhost"},
        {"c_port": "8443"},
        {"c_server_name": "other.example"},
    ],
)
def test_the_stored_key_does_not_follow_a_new_address(
    env: Env, change: dict[str, str]
) -> None:
    connection_id = _add(env)
    path = f"/connections/{connection_id}"
    before = _state(env, connection_id)
    response = env.post("admin", path, _form(p_app_feed_key="", **change))
    assert response.status_code == 200 and "Enter it again" in response.text
    assert _state(env, connection_id) == before
    entered = _form(p_app_feed_key=PASSWORD, **change)
    assert env.post("admin", path, entered).status_code == 303
    # Something that does not move the address keeps the key.
    same = _form(p_app_feed_key="", c_timeout_seconds="7", **change)
    assert env.post("admin", path, same).status_code == 303


def test_the_stored_secret_does_not_follow_a_new_sign_in_address(env: Env) -> None:
    install_connector_source(lambda: ConnectorRegistry((OIDC,)))
    form = {
        "kind": "oidc",
        "name": "Staff sign-in",
        "c_issuer": "https://sign-in.example.test",
        "c_client_id": "made-up-client",
        "p_client_secret": PASSWORD,
    }
    added = env.post("admin", "/connections/new", {**form, "reaches": "real"})
    assert added.status_code == 303, added.text
    path = f"/connections/{added.headers['location'].rsplit('/', 1)[1]}"

    moved = {**form, "c_issuer": "https://elsewhere.example.test"}
    response = env.post("admin", path, {**moved, "p_client_secret": ""})

    assert response.status_code == 200 and "Enter it again" in response.text
    assert env.post("admin", path, moved).status_code == 303


def test_a_new_database_line_or_range_asks_the_sealed_values_again(env: Env) -> None:
    install_connector_source(lambda: ConnectorRegistry((RADIUS,)))
    line = "postgresql://made-up@localhost/radius"
    form = {
        "kind": "freeradius",
        "name": "Sign-in server",
        "allowed_range": "192.0.2.0/24",
        "p_freeradius_dsn": line,
        "p_row_key": PASSWORD,
    }
    added = env.post("admin", "/connections/new", {**form, "reaches": "real"})
    assert added.status_code == 303, added.text
    path = f"/connections/{added.headers['location'].rsplit('/', 1)[1]}"
    unchanged = {**form, "p_freeradius_dsn": "", "p_row_key": ""}
    assert env.post("admin", path, unchanged).status_code == 303

    for change in (
        {"p_freeradius_dsn": line + "2"},
        {"allowed_range": "198.51.100.0/24"},
    ):
        response = env.post("admin", path, {**unchanged, **change})
        assert response.status_code == 200 and "Enter it again" in response.text


def test_the_page_has_no_switch_for_encryption(env: Env) -> None:
    page = env.client("admin").get("/connections/new?kind=app_feed").text
    assert "c_tls" not in page


@pytest.mark.parametrize("environment", ["", "production"])
def test_the_test_sends_no_key_unencrypted_outside_development(
    env: Env, monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    connection_id = _add(env)
    path = f"/connections/{connection_id}"
    monkeypatch.setattr(settings, "environment", environment)
    _ask(env, path)
    _work(env)
    assert _state(env, connection_id)[0] != "enabled"
    assert _state(env, connection_id)[2] == ["target_refused"]
    assert _OtherApp.asked == []


@pytest.mark.parametrize(
    "field",
    [
        "name",
        "c_address",
        "c_port",
        "c_source_application",
        "c_server_name",
        "c_ca_certificate",
        "c_timeout_seconds",
        "allowed_range",
        "p_app_feed_key",
    ],
)
def test_a_nul_character_is_an_ordinary_field_error(env: Env, field: str) -> None:
    response = env.post(
        "admin", "/connections/new", _new_form(**{field: "1\x00two-made"})
    )
    assert response.status_code == 200
    assert "a character that cannot be stored" in response.text


def test_a_nul_character_in_a_flow_or_the_kind_is_no_error_page(env: Env) -> None:
    connection_id = _add(env)
    path = f"/connections/{connection_id}"
    flow = {**FLOW_FORM, "staff_status__batch_limit": "1\x00"}
    assert env.post("admin", f"{path}/flows/staff_status", flow).status_code == 200
    assert (
        env.post("admin", "/connections/new", _new_form(kind="a\x00")).status_code
        == 404
    )
    assert env.client("admin").get("/connections/new?kind=a%00").status_code == 404
    assert env.post("admin", f"{path}/flows/a%00", FLOW_FORM).status_code == 404


@pytest.mark.parametrize("new_key", [True, False])
def test_a_result_belongs_to_the_settings_and_the_key_it_was_made_with(
    env: Env, new_key: bool
) -> None:
    connection_id = _add(env)
    path = f"/connections/{connection_id}"
    _ask(env, path)
    _work(env)
    assert _state(env, connection_id)[1] == "valid"

    entered = "a-new-made-up-key-5c1e" if new_key else ""
    other = _form(c_timeout_seconds="7", p_app_feed_key=entered)
    assert env.post("admin", path, other).status_code == 303
    assert _state(env, connection_id)[1] == "pending"
    back = _form(p_app_feed_key="")
    assert env.post("admin", path, back).status_code == 303

    page = env.client("admin").get(path).text
    if new_key:  # the earlier settings were never tried with this key
        assert _state(env, connection_id)[1] == "pending"
        assert "Not tested" in page and "Test passed" not in page
    else:
        assert _state(env, connection_id)[1] == "valid"
        assert "Test passed" in page
