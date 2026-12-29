"""Every place that names a connection offers those that are set up and can do
what it needs, and says of a kept name that is none of them."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_network_control import connections, settings

TENANT = uuid4()
#: A made-up integrator: what each connection can do.
CAN = {
    "both": {"acs.parameter.read.v1", "acs.device.change.v1"},
    "reads": {"acs.parameter.read.v1", "acs.device.registered.v1"},
}
HELD = {name: uuid4() for name in CAN}
ASKED = ("acs.parameter.read.v1", "acs.device.change.v1")


@pytest.fixture(autouse=True)
def integrator(monkeypatch: pytest.MonkeyPatch) -> None:
    def listed(db: object, tenant_id: object, capabilities: tuple[str, ...]):
        return {n: HELD[n] for n, can in CAN.items() if can & set(capabilities)}

    monkeypatch.setattr(connections, "_listing", lambda: listed)


def test_only_a_connection_that_can_do_it_is_offered() -> None:
    assert connections.offered(None, TENANT, ASKED) == (
        ("both", "both"),
        ("reads", "reads"),
    )
    assert connections.offered(None, TENANT, ASKED, every=True) == (("both", "both"),)


def test_a_kept_name_is_taken_over_or_said_to_be_not_found() -> None:
    listed = connections.set_up(None, TENANT, ASKED)
    assert connections.said("both", listed) == connections.SET_UP
    assert connections.said("typed before", listed) == connections.NOT_FOUND
    assert connections.said("", listed) == ""


def test_the_new_device_list_takes_only_a_server_that_is_set_up() -> None:
    spec = settings.CALL_IN_CONNECTION
    assert spec.choices(None, TENANT) == (("reads", "reads"),)
    spec.write_check(None, TENANT, "reads")
    spec.write_check(None, TENANT, "")
    with pytest.raises(ValueError):
        spec.write_check(None, TENANT, "both")


def test_the_settings_page_says_a_stored_name_is_not_found() -> None:
    from dotmac_settings_admin import workspace

    options = workspace._options_for(
        "network_control",
        SimpleNamespace(area="network", key="call_in_connection"),
        settings.CALL_IN_CONNECTION,
        "typed before",
        {
            "settings_admin.not_chosen": "Not chosen",
            "settings_admin.not_found_choose": "not found, choose one",
        },
        SimpleNamespace(),  # stands for the database: only handed on
        TENANT,
    )
    assert options == [
        ("", "Not chosen"),
        ("reads", "reads"),
        ("typed before", "typed before: not found, choose one"),
    ]
