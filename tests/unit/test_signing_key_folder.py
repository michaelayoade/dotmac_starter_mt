"""The signing key is sealed under a key only the signer holds. Made-up keys."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel import signing_key


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    held: dict[str, str] = {}
    monkeypatch.setattr(
        signing_key, "resolve", lambda db, spec, tenant_id: held.get(spec.key, "")
    )
    monkeypatch.setattr(
        signing_key,
        "upsert_by_key",
        lambda db, domain, key, value, tenant_id: held.__setitem__(key, value),
    )
    yield held
    signing_key.install({}, "")


def _key() -> signing_key.SealedSigningKey:
    spec = lambda name: SimpleNamespace(key=name, domain="made_up")  # noqa: E731
    return signing_key.SealedSigningKey("made.up", spec("private"), spec("public"))


DB = SimpleNamespace(flush=lambda: None)


def test_another_program_neither_opens_nor_makes_it(store) -> None:
    signing_key.install({"ak-1": b"1" * 32}, "ak-1")
    key = _key()
    assert key.ensure(DB)
    assert store["private"].startswith(signing_key.PREFIX + "ak-1:")
    signing_key.install({}, "")
    with pytest.raises(signing_key.SigningKeyError):
        key.load(DB)
    store.clear()
    with pytest.raises(signing_key.SigningKeyError):
        key.ensure(DB)


def test_rotation_seals_the_same_key_again(store) -> None:
    signing_key.install({"ak-1": b"1" * 32}, "ak-1")
    key = _key()
    key.ensure(DB)
    public = store["public"]
    signing_key.install({"ak-1": b"1" * 32, "ak-2": b"2" * 32}, "ak-2")
    key.ensure(DB)
    assert store["private"].startswith(signing_key.PREFIX + "ak-2:")
    assert store["public"] == public
    assert key.load(DB) is not None
