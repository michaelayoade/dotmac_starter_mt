"""A secret the web process opens, bound to person, plane and purpose."""

from __future__ import annotations

import uuid

import pytest
from cryptography.fernet import Fernet
from dotmac_kernel import person_sealed as ps
from dotmac_kernel import settings_crypto as sc

WHO = {
    "purpose": "second_factor.totp",
    "plane": "tenant",
    "subject_id": uuid.uuid4(),
    "organisation_id": uuid.uuid4(),
}
SECRET = "generated-" + uuid.uuid4().hex


def _key(key_id: str, *, active: bool = True, settings_key: str = "") -> sc.AppKey:
    """What a WEB process holds: no private half."""
    return sc.AppKey(
        key_id=key_id,
        active=active,
        settings_key=settings_key or Fernet.generate_key().decode(),
        outside_public=bytes(32),
    )


@pytest.fixture(autouse=True)
def _keys():
    sc.install_app_keys([_key("ak-one")])
    yield
    sc.clear_app_keys()


def test_web_opens_what_it_sealed() -> None:
    stored = ps.seal_person_secret(SECRET, **WHO)
    assert stored.startswith("sealed:v1:ak-one:") and (SECRET not in stored)
    assert (ps.open_person_secret(stored, **WHO) == SECRET) is True


@pytest.mark.parametrize(
    "change",
    [
        {"purpose": "other"},
        {"plane": "platform"},
        {"subject_id": uuid.uuid4()},
        {"organisation_id": uuid.uuid4()},
        {"organisation_id": None},
    ],
)
def test_any_different_value_refuses(change: dict) -> None:
    stored = ps.seal_person_secret(SECRET, **WHO)
    with pytest.raises(ps.PersonSecretError) as caught:
        ps.open_person_secret(stored, **{**WHO, **change})
    assert (SECRET in str(caught.value)) is False


def test_no_key_no_fallback() -> None:
    sc.clear_app_keys()
    with pytest.raises(ps.PersonSecretError, match="no app key"):
        ps.seal_person_secret(SECRET, **WHO)
    with pytest.raises(ps.PersonSecretError):
        ps.open_person_secret(SECRET, **WHO)


def test_reseal_moves_to_the_active_key() -> None:
    old = _key("ak-one")
    sc.install_app_keys([old])
    stored = ps.seal_person_secret(SECRET, **WHO)
    sc.install_app_keys(
        [_key("ak-one", active=False, settings_key=old.settings_key), _key("ak-two")]
    )
    moved = ps.reseal_person_secret(stored, **WHO)
    assert moved.startswith("sealed:v1:ak-two:")
    assert (ps.open_person_secret(moved, **WHO) == SECRET) is True
