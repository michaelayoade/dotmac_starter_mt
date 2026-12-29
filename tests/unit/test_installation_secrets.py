"""D-2340: the secret API keys are hashed with comes from the installation."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel import machine_auth
from dotmac_kernel.app_health import KERNEL_SECTIONS, NOT_WORKING, WORKING
from dotmac_kernel.config import machine_key_errors, settings
from dotmac_kernel.secret_sources import clear_secret_source, install_secret_source

(SECTION,) = (s for s in KERNEL_SECTIONS if s.code == "kernel.api_keys")


@pytest.fixture(autouse=True)
def nothing_held(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(settings, "session_hash_secret", "made-up-session-secret")
    monkeypatch.setattr(settings, "machine_credential_hmac_key", "")
    clear_secret_source()
    yield
    clear_secret_source()


def _started() -> str:
    """One process of the installation: its composition, then a key's hash."""
    clear_secret_source()
    machine_auth.hold_installation_secrets()
    return machine_auth.hash_machine_key("dm_made_up")


def test_a_key_holds_after_a_restart_and_on_a_second_server() -> None:
    assert _started() == _started()
    (line,) = SECTION.read(None)  # type: ignore[arg-type]
    assert line.state == WORKING


def test_another_installation_does_not_know_the_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = _started()
    monkeypatch.setattr(settings, "session_hash_secret", "another-made-up-secret")
    assert _started() != first


@pytest.mark.parametrize("said", ["", "  ", "dev-insecure-change-me"])
def test_without_a_secret_of_its_own_it_is_said_to_be_missing(
    monkeypatch: pytest.MonkeyPatch, said: str
) -> None:
    monkeypatch.setattr(settings, "session_hash_secret", said)
    machine_auth.hold_installation_secrets()
    assert not machine_auth.machine_keys_ready()
    (line,) = SECTION.read(None)  # type: ignore[arg-type]
    assert line.state == NOT_WORKING
    assert "SESSION_HASH_SECRET" in line.value


_OWN = "made-up-secret-for-api-keys-only-0123456789"


def test_without_an_own_secret_the_derived_one_is_used_and_said() -> None:
    _started()
    assert machine_auth.machine_key_source() == "SESSION_HASH_SECRET"
    (line,) = SECTION.read(None)  # type: ignore[arg-type]
    assert "from SESSION_HASH_SECRET" in line.value
    assert "ends every API key, connections between applications" in line.value
    assert "made-up-session-secret" not in line.value


def test_an_own_secret_is_used_and_outlasts_a_new_session_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    derived = _started()
    monkeypatch.setattr(settings, "machine_credential_hmac_key", _OWN)
    own = _started()
    assert own != derived, "setting it later ends the keys made before, as said"
    monkeypatch.setattr(settings, "session_hash_secret", "another-made-up-secret")
    assert _started() == own
    (line,) = SECTION.read(None)  # type: ignore[arg-type]
    assert "from MACHINE_CREDENTIAL_HMAC_KEY" in line.value
    assert "ends every API key, connections between applications" in line.value
    assert _OWN not in line.value


@pytest.mark.parametrize("said", ["too-short", "made-up-session-secret"])
def test_an_own_secret_that_cannot_be_used_is_not_replaced(
    monkeypatch: pytest.MonkeyPatch, said: str
) -> None:
    monkeypatch.setattr(settings, "machine_credential_hmac_key", said)
    machine_auth.hold_installation_secrets()
    assert not machine_auth.machine_keys_ready()
    assert machine_key_errors(settings)
    (line,) = SECTION.read(None)  # type: ignore[arg-type]
    assert line.state == NOT_WORKING
    assert "MACHINE_CREDENTIAL_HMAC_KEY" in line.value
    assert said not in line.value


def test_a_source_the_product_installed_stays() -> None:
    class Own:
        def load(self) -> dict[str, str]:
            return {machine_auth.MACHINE_KEY_SECRET_NAME: "made-up-own-secret"}

    install_secret_source(Own())
    before = machine_auth.hash_machine_key("dm_made_up")
    machine_auth.hold_installation_secrets()
    assert machine_auth.hash_machine_key("dm_made_up") == before
