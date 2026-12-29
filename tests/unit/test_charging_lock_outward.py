"""One answer to "does this reach real people" (N2, T1 to T5): connections and
the application's own mail, and the strictest of an application's parts.

Not run: testing is off."""

from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotmac_integration import connections, lifecycle
from dotmac_kernel import channels, config
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import charging_switch

TENANT = uuid.uuid4()


@pytest.fixture(autouse=True)
def _nothing_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "_production", [])
    monkeypatch.setattr(config, "_mail", [])
    monkeypatch.setattr(config, "_not_production", [])


@pytest.mark.parametrize(
    ("parts", "production", "mail"),
    [
        ([(False, True)], False, True),
        ([(False, False)], False, False),
        ([(True, True), (False, True)], True, True),
        ([(False, True), (True, True)], True, True),
        ([(False, True), (False, False)], False, False),
        ([(False, False), (False, True)], False, False),
    ],
)
def test_the_strictest_part_wins(parts, production, mail) -> None:
    for said_production, said_mail in parts:
        config.keep_production(said_production, mail_reaches_nobody=said_mail)
    assert config.in_production() is production
    assert config.own_mail_reaches_nobody() is mail


def test_a_process_that_kept_nothing_is_production_and_reaches() -> None:
    assert config.in_production() is True
    assert config.own_mail_reaches_nobody() is False


@pytest.mark.parametrize("said", [True, False])
def test_the_applications_own_mail_is_among_the_real(monkeypatch, said) -> None:
    monkeypatch.setattr(
        channels, "outward_reader", lambda: lambda *a: (("Live",), ("Lab",))
    )
    config.keep_production(False, mail_reaches_nobody=said)
    found = channels.outward(None, TENANT)
    assert found.said_test == (("Lab", channels.OWN_MAIL) if said else ("Lab",))
    assert found.real == (("Live",) if said else ("Live", channels.OWN_MAIL))


def test_no_reader_counts_as_real(monkeypatch) -> None:
    monkeypatch.setattr(channels, "outward_reader", lambda: None)
    config.keep_production(False, mail_reaches_nobody=True)
    assert channels.outward(None, TENANT).real


@pytest.mark.parametrize("production", [True, False])
def test_production_adds_no_test_connection(production) -> None:
    config.keep_production(production)

    def plugin(key):
        raise LookupError("reached the registry")

    refused = lifecycle.LifecycleError if production else LookupError
    with pytest.raises(refused):
        lifecycle.create_draft(
            None,
            registry=SimpleNamespace(plugin=plugin),
            connector_key="x",
            name="One",
            environment="test",
        )


@pytest.mark.parametrize(
    ("capabilities", "production", "asked"),
    [
        (("email.send.v1",), False, True),
        (("email.send.v1",), True, False),
        (("payments.intent.v1",), False, False),
        (("payments.intent.v1", "email.send.v1"), False, True),
    ],
)
def test_who_is_asked_what_it_reaches(capabilities, production, asked) -> None:
    config.keep_production(production)
    manifest = SimpleNamespace(
        capabilities=tuple(SimpleNamespace(capability_id=c) for c in capabilities)
    )
    assert connections.asks_reaches(manifest) is asked


def _installation(monkeypatch, *, environment: str = "", mail: str = "") -> None:
    monkeypatch.setattr(config.settings, "environment", environment)
    monkeypatch.setattr(config.settings, "own_mail_reaches_nobody", mail)


def _start(*, attached: bool = False, environment=None, mail=None) -> None:
    """What ``create_app`` does with one part."""
    production = config.resolve_production(environment, attached=attached)
    said = config.resolve_own_mail(mail, attached=attached, production=production)
    config.keep_production(production, mail_reaches_nobody=said)


def _real(monkeypatch) -> str | None:
    monkeypatch.setattr(channels, "outward_reader", lambda: lambda *a: ((), ()))
    return charging_switch.reaches_real_people(None, TENANT)


@pytest.mark.parametrize("word", ["yes", " YES "])
def test_the_installation_says_its_mail_reaches_nobody(monkeypatch, word) -> None:
    _installation(monkeypatch, environment="test", mail=word)
    _start()
    assert _real(monkeypatch) is None
    assert channels.outward(None, TENANT).said_test == (channels.OWN_MAIL,)


@pytest.mark.parametrize("word", ["", "  ", "no"])
def test_without_the_word_it_is_shut(monkeypatch, word) -> None:
    _installation(monkeypatch, environment="test", mail=word)
    _start()
    said = _real(monkeypatch)
    assert said.startswith("This installation hasn't said")
    assert "OWN_MAIL_REACHES_NOBODY" in said


@pytest.mark.parametrize("word", ["true", "1", "ja"])
def test_another_word_stops_the_start(monkeypatch, word) -> None:
    _installation(monkeypatch, environment="test", mail=word)
    with pytest.raises(ValueError, match="must be yes or no"):
        _start()


@pytest.mark.parametrize("environment", ["", "production", "staging", "rehearsal"])
def test_production_refuses_to_start_with_it(monkeypatch, environment) -> None:
    _installation(monkeypatch, environment=environment, mail="yes")
    with pytest.raises(ValueError, match="can't be said in production"):
        _start()


@pytest.mark.parametrize(("assembly", "word"), [(False, "yes"), (True, "")])
def test_the_code_alone_opens_nothing(monkeypatch, assembly, word) -> None:
    _installation(monkeypatch, environment="test", mail=word)
    _start(mail=assembly)
    assert config.own_mail_reaches_nobody() is False


@pytest.mark.parametrize(
    ("assembly", "word", "open_"), [(True, "", True), (None, "yes", False)]
)
def test_an_attached_part_says_it_itself(monkeypatch, assembly, word, open_) -> None:
    _installation(monkeypatch, mail=word)
    _start(attached=True, environment="test", mail=assembly)
    assert config.own_mail_reaches_nobody() is open_


@pytest.mark.parametrize("order", [(True, None), (None, True)])
def test_one_part_silent_about_its_mail_reaches(monkeypatch, order) -> None:
    _installation(monkeypatch)
    for said in order:
        _start(attached=True, environment="test", mail=said)
    assert config.own_mail_reaches_nobody() is False


@pytest.mark.parametrize(
    ("environment", "parts", "shut"),
    [
        ("test", [None], True),  # a silent attached part: production all the same
        ("", [None], False),
        ("production", [None], False),
        ("", ["test", "production"], True),
        ("", ["production", "test"], True),
    ],
)
def test_parts_that_do_not_agree_about_production(
    monkeypatch, environment, parts, shut
) -> None:
    _installation(monkeypatch, environment=environment)
    for said in parts:
        _start(attached=True, environment=said)
    found = _real(monkeypatch)
    assert config.in_production()
    assert (found is not None and "don't agree" in found) is shut


def test_a_connection_and_unsaid_mail_are_both_said(monkeypatch) -> None:
    _installation(monkeypatch, environment="test")
    _start()
    monkeypatch.setattr(channels, "outward_reader", lambda: lambda *a: (("Live",), ()))
    said = charging_switch.reaches_real_people(None, TENANT)
    assert "Live" in said and "OWN_MAIL_REACHES_NOBODY" in said
    _installation(monkeypatch, environment="test", mail="yes")
    monkeypatch.setattr(config, "_mail", [])
    _start()
    said = charging_switch.reaches_real_people(None, TENANT)
    assert "Live" in said and "OWN_MAIL" not in said


@pytest.mark.parametrize(
    ("named", "production", "row"),
    [
        (("Lab",), False, "Said to reach nobody real: Lab"),
        ((), False, None),
        (("Lab",), True, None),
    ],
)
def test_the_preview_says_what_was_said_to_be_a_test(
    monkeypatch, named, production, row
) -> None:
    config.keep_production(production)
    monkeypatch.setattr(channels, "outward_reader", lambda: lambda *a: ((), named))
    monkeypatch.setattr(charging_switch, "active_contributions", lambda point: [])
    monkeypatch.setattr(charging_switch, "say_missing", lambda point: ())
    monkeypatch.setattr(
        charging_switch,
        "_ran_before_restore",
        stand_in(charging_switch._ran_before_restore, lambda *a: False),
    )
    switch = SimpleNamespace(from_day=None)
    ctx = SimpleNamespace(
        db=SimpleNamespace(scalar=lambda query: switch), tenant_id=TENANT
    )
    shown = charging_switch.would_ask(ctx, str(uuid.uuid4()))
    said = [line[0] for line in shown.rows if line[0].startswith("Said to reach")]
    assert said == ([row] if row else [])


@pytest.mark.parametrize("path", ["app/assembly.py", "app/example/assembly.py"])
def test_no_shipped_assembly_states_it(path) -> None:
    text = (Path(__file__).resolve().parents[2] / path).read_text("utf-8")
    assert "own_mail_reaches_nobody" not in text
