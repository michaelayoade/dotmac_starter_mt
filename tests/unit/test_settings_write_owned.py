"""A setting that names an owning command is written by that command only."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_kernel import settings_resolver
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import (
    SettingChangeContext,
    SettingSpec,
    SettingValueType,
    write_owned,
)

OWNED = SettingSpec(
    domain=SettingDomain("integration"),
    key="test.owned_value",
    value_type=SettingValueType("integer"),
    default=1,
    label="Owned",
    owned_by="made_up.command",
    change_in="a made-up page",
)


@pytest.fixture(autouse=True)
def _registered(monkeypatch: pytest.MonkeyPatch) -> None:
    # Only for this test: a setting left registered would be every app's.
    monkeypatch.setitem(settings_resolver._REGISTRY, (OWNED.domain, OWNED.key), OWNED)


class _NoDatabase:
    def __getattr__(self, name: str) -> None:
        raise AssertionError(f"refused only after the database was used: {name}")


@pytest.mark.parametrize(
    ("changes", "said"),
    [
        ({"command": "another.command"}, "is not written by the command"),
        ({"command": ""}, "is not written by the command"),
        ({"changed_by": SettingChangeContext()}, "a person and a reason"),
        ({"reason": "  "}, "a person and a reason"),
    ],
)
def test_a_write_that_is_not_the_owners_is_refused(changes, said) -> None:
    given = {
        "command": "made_up.command",
        "scope": SettingScope.tenant(uuid4()),
        "changed_by": SettingChangeContext(actor_party_id=uuid4()),
        "reason": "made up",
        **changes,
    }
    with pytest.raises(ValueError, match=said):
        write_owned(_NoDatabase(), OWNED, 2, **given)


def test_an_unregistered_setting_is_refused() -> None:
    stray = SettingSpec(
        domain=SettingDomain("integration"),
        key="test.never_registered",
        value_type=SettingValueType("integer"),
        default=1,
        label="Stray",
        owned_by="made_up.command",
    )
    with pytest.raises(KeyError):
        write_owned(
            _NoDatabase(),
            stray,
            2,
            command="made_up.command",
            scope=SettingScope.tenant(uuid4()),
            changed_by=SettingChangeContext(actor_party_id=uuid4()),
            reason="made up",
        )
