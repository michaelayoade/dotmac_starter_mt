"""Optional parts of a manifest, send again of an unknown kind, and what a change
form offers.
Written from the rules, not run."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_connector_freeradius.plugin import PLUGIN as RADIUS
from dotmac_connector_mailcow.plugin import PLUGIN as MAILCOW
from dotmac_connector_oidc.plugin import PLUGIN as OIDC
from dotmac_connector_paystack.checkout import PLUGIN as CHECKOUT
from dotmac_connector_routeros import PLUGIN as ROUTEROS
from dotmac_connector_webhook.plugin import PLUGIN as WEBHOOK
from dotmac_integration import connection_test, connections, web
from dotmac_integration.discovery import discover
from dotmac_kernel import other_work, record_kind
from dotmac_kernel.lists import ActionField
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_template_studio import notices


def test_a_connector_without_an_address_range_draws_its_form() -> None:
    assert CHECKOUT.manifest.fleet_targets is None

    drawn = web._form_context(CHECKOUT, {})

    assert drawn["has_range"] is False
    assert [b.name for b in drawn["secrets"]] == ["api_secret_key"]
    assert CHECKOUT.manifest.fleet_port_ranges == ()


def test_it_is_no_connection_for_a_group_of_devices() -> None:
    assert connection_test._shared(CHECKOUT, {}) is False


def test_a_declared_ceiling_is_still_asked_for() -> None:
    assert web._form_context(WEBHOOK, {})["has_range"] is True


def test_send_again_of_an_unknown_kind_goes_where_a_private_word_goes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: dict[str, object] = {}
    monkeypatch.setattr(
        notices,
        "reach_address",
        stand_in(notices.reach_address, lambda *a, **said: asked.update(said) or None),
    )
    channel = SimpleNamespace(code="email", address=notices.email_address)

    notices.address_for(None, None, None, channel, None)

    assert asked["private"] is True and asked["proved_only"] is True


def _change_form(
    item: ActionField, held: str, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, ...]:
    """The names a change form offers for a record holding ``held``."""
    form = object.__new__(record_kind._ChangeForm)
    form.fields = {item.name: (item, str)}
    form.columns = {item.name: SimpleNamespace(choices=())}
    monkeypatch.setattr(record_kind, "_allowed", lambda *a: (item.name,))
    monkeypatch.setattr(form, "_stored", lambda *a: {item.name: held})
    return form._work_out(SimpleNamespace(), "r1")[0]


@pytest.mark.parametrize(
    ("held", "offered"), [("clerk", ("who",)), ("", ("who",)), ("gone", ())]
)
def test_a_role_it_holds_can_be_changed_and_a_role_that_is_gone_is_kept(
    held: str, offered: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    item = ActionField(
        "who",
        LocalizedText("t.who", "Who"),
        kind="select",
        options=lambda ctx: [("clerk", "Clerk")],
    )

    assert _change_form(item, held, monkeypatch) == offered


@pytest.mark.parametrize(
    ("there", "held", "offered"),
    [(True, "Ticket 7", ("job",)), (False, "Ticket 7", ()), (False, "", ("job",))],
)
def test_the_other_applications_job_is_offered_where_there_is_a_box(
    there: bool,
    held: str,
    offered: tuple[str, ...],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    box = other_work.OtherWorkChoices("t.table")
    monkeypatch.setattr(box, "more", lambda ctx: there)
    item = ActionField("job", LocalizedText("t.job", "Job"), kind="select", options=box)

    assert _change_form(item, held, monkeypatch) == offered


@pytest.mark.parametrize(
    ("plugin", "name"), [(OIDC, "issuer"), (MAILCOW, "server"), (ROUTEROS, "tls")]
)
def test_an_address_under_another_name_asks_for_the_secret_again(
    plugin: object, name: str
) -> None:
    assert name in {f.name for f in connections.fields_of(plugin.manifest)}
    assert name in connections._DESTINATION


#: Setting names that say where a connection goes, or whom it trusts there.
_PLACES = ("address", "port", "server_name", "ca_certificate", "issuer", "server")
_PLACES += ("base_url", "host", "url", "endpoint")
_PLACES += ("host_key", "ssh_host_key", "certificate_fingerprint", "ssh_port")
_PLACES += ("urls", "hosts", "servers", "addresses")
_PLACE_ENDS = ("_url", "_issuer", "_server", "_host", "_endpoint", "_address")
_PLACE_ENDS += ("_urls", "_hosts", "_servers", "_addresses")
#: Value formats that name a place.
_PLACE_FORMATS = ("uri", "url", "hostname", "host", "ipv4", "ipv6", "issuer")


def _says_where(field: object) -> bool:
    """By its name, its format, or a pattern that takes a web address."""
    if field.kind == "boolean":  # a yes/no is no place
        return False
    return (
        field.name in _PLACES
        # a number ("max_block_addresses") names no place by how it ends
        or (field.kind != "number" and field.name.endswith(_PLACE_ENDS))
        or field.rule.get("format") in _PLACE_FORMATS
        or str(field.rule.get("pattern", "")).startswith("^http")
    )


@pytest.mark.parametrize(
    ("name", "kind", "rule", "where"),
    [
        ("callback_address", "text", {}, True),
        ("token_issuer", "text", {}, True),
        ("target", "text", {"format": "uri"}, True),
        ("max_block_addresses", "number", {}, False),
        ("updated_since", "text", {"format": "date-time"}, False),
        ("only_server", "boolean", {}, False),
    ],
)
def test_a_setting_that_says_where_is_known_by_name_or_format(
    name: str, kind: str, rule: dict[str, str], where: bool
) -> None:
    assert _says_where(SimpleNamespace(name=name, kind=kind, rule=rule)) is where


def test_every_installed_setting_that_says_where_asks_for_the_secrets_again() -> None:
    """By its name, or by a pattern that takes a web address: a connector that
    names its address another way is a finding here."""
    registry = discover()
    assert registry.plugins and not registry.faults

    missed = [
        f"{manifest.connector_key}: {field.name}"
        for manifest in registry.manifests
        if manifest.secrets_asked
        for field in connections.fields_of(manifest)
        if _says_where(field) and field.name not in connections._DESTINATION
    ]

    assert missed == []


def test_the_radius_range_binds_its_two_disconnect_ports_and_no_other() -> None:
    assert RADIUS.manifest.fleet_port_ranges

    targets, wrong = connections.range_targets(RADIUS, {"port": 5432}, "192.0.2.0/24")

    assert wrong is None
    assert [(t.protocol, t.first_port, t.last_port) for t in targets] == [
        ("udp", 1700, 1700),
        ("udp", 3799, 3799),
    ]


def test_the_radius_form_says_what_its_range_is_for_and_asks_no_port() -> None:
    drawn = web._form_context(RADIUS, {})

    assert drawn["has_range"] is True
    assert "end a session" in drawn["range_label"]
    assert "sealed line" in drawn["range_note"]
    assert "port" not in {f.name for f in drawn["fields"]}
    assert RADIUS.secrets_that_say_where == ("freeradius_dsn",)


def test_a_mistyped_web_address_gives_a_sentence_and_no_range() -> None:
    config = {"address": "https://[x"}

    targets, wrong = connections.range_targets(WEBHOOK, config, "192.0.2.0/24")

    assert targets == () and wrong
