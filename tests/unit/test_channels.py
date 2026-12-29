"""One list of channels: who reaches a person, and a named connection."""

from uuid import uuid4

import pytest
from dotmac_kernel import channels, consent


def _on(code: str, on: bool = True) -> channels.Connection:
    return channels.Connection(uuid4(), code, channels.channel(code), on)


def test_an_unknown_channel_is_the_strictest() -> None:
    said = channels.channel("unheard_of")
    assert said.approved_text and not said.marketing
    assert not channels.usable(said, "marketing")


def test_a_connector_cannot_change_a_known_address_kind() -> None:
    said = channels.fitted(channels.Channel("sms", "X", channels.EMAIL))
    assert said.address == channels.PHONE
    assert consent.normalize_address("sms", "+234 801") == "234801"


def test_reaching_takes_a_yes_and_one_connection_a_channel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = {
        "email": [channels.Held("a@example.test", agreed=False)],
        "whatsapp": [channels.Held("234801", agreed=True)],
    }
    monkeypatch.setattr(
        channels, "_ADDRESSES", [lambda db, t, p, code: held.get(code, [])]
    )
    monkeypatch.setattr(consent, "suppression_reason", lambda *a, **k: None)
    choices = [_on("sms"), _on("email"), _on("whatsapp", False), _on("whatsapp")]
    found = channels.reaching(
        None,  # type: ignore[arg-type]
        uuid4(),
        uuid4(),
        purpose="marketing",
        choices=[*choices, _on("whatsapp")],
        every=True,
    )
    assert found == []  # the off one keeps WhatsApp: no other takes over


def test_marketing_is_marketing_and_an_unknown_channel_only_answers() -> None:
    assert consent.is_marketing("marketing")
    assert not channels.usable(channels.channel("unheard_of"), "service")


def test_e_mail_does_not_claim_delivery() -> None:
    assert not channels.channel("email").reports_delivery
    assert channels.channel("whatsapp").reports_delivery
