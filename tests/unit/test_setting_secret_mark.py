"""The row's secret mark is the code's, because the database trusts the mark.

Kernel `0048` hides a row from a login that may only read by `is_secret`.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from dotmac_kernel import settings_crypto as sc
from dotmac_kernel import settings_resolver as sr
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import DomainSetting, SettingDomain

TENANT = uuid4()


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(sc.KEY_ENV_VAR, Fernet.generate_key().decode())


def _declare(key: str, *, is_secret: bool) -> sr.SettingSpec[str]:
    spec: sr.SettingSpec[str] = sr.SettingSpec(
        domain=SettingDomain.auth,
        key=key,
        value_type=SettingValueType.string,
        default="",
        is_secret=is_secret,
    )
    sr._REGISTRY.pop((SettingDomain.auth, key), None)
    sr.register_specs([spec])
    return spec


@pytest.fixture
def key() -> Iterator[str]:
    name = f"mark_{uuid4().hex[:8]}"
    yield name
    sr._REGISTRY.pop((SettingDomain.auth, name), None)


@pytest.mark.parametrize("write", [sr.upsert_by_key, sr.ensure_by_key])
@pytest.mark.parametrize("secret", [True, False])
def test_a_new_row_carries_the_specs_mark(db, key, write, secret) -> None:
    _declare(key, is_secret=secret)
    row = write(db, SettingDomain.auth, key, "value", scope=SettingScope.tenant(TENANT))
    assert row.is_secret is secret


@pytest.mark.parametrize("secret", [True, False])
def test_overwriting_brings_an_old_rows_mark_to_the_specs(db, key, secret) -> None:
    """Both ways: a setting that became secret, and one that stopped being."""
    db.add(
        DomainSetting(
            tenant_id=TENANT,
            scope_kind="tenant",
            domain=SettingDomain.auth,
            key=key,
            value_type=SettingValueType("string"),
            value_text="old",
            is_secret=not secret,
        )
    )
    db.flush()
    _declare(key, is_secret=secret)

    row = sr.upsert_by_key(
        db, SettingDomain.auth, key, "new", scope=SettingScope.tenant(TENANT)
    )
    assert row.is_secret is secret
    assert (row.value_text != "new") is secret
