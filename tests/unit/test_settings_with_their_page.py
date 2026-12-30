"""A part of money flows only one variant offers, and subscriptions that charge
nothing (D-2244, sets FC07 and FC09). Not run."""

from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import settings_resolver
from dotmac_kernel.lists import ActionRefused
from dotmac_money_flows import arrangement_records, pay_back

_WITHOUT = """
import sys

class Absent:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("dotmac_billing", "dotmac_money_flows"):
            raise ModuleNotFoundError(name, name=name)

sys.meta_path.insert(0, Absent())
import dotmac_subscriptions
from dotmac_subscriptions.charged_elsewhere import module_charged_elsewhere
assert "money_flows" in module_charged_elsewhere.works_with
try:
    dotmac_subscriptions.module
except ModuleNotFoundError:
    print("needs them")
"""


def test_without_its_page_a_switch_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    for spec in (pay_back.ON, arrangement_records.PORTAL):
        monkeypatch.delitem(
            settings_resolver._REGISTRY, (spec.domain, spec.key), raising=False
        )
    # neither reads the database: nothing is there to be switched on
    assert arrangement_records.portal_open(None, uuid4()) is False
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    with pytest.raises(ActionRefused) as caught:
        pay_back.ask_for_order(
            ctx, uuid4(), None, "why", "key", of_order=("sales", "order", "1")
        )
    assert caught.value.reason == pay_back._OFF.message_id


def test_the_variant_with_the_pages_has_every_setting_of_them() -> None:
    from dotmac_money_flows.with_accounts import module_with_accounts

    shown = {
        field.key
        for page in module_with_accounts.settings_pages
        for field in page.fields
    }
    for spec, _ in pay_back.SETTINGS:
        assert spec.key in shown
        assert settings_resolver.get_spec(spec.domain, spec.key) == spec
    for spec in arrangement_records.SPECS:
        assert spec.key in shown
        assert settings_resolver.get_spec(spec.domain, spec.key) == spec


def test_subscriptions_that_charge_nothing_need_no_billing() -> None:
    said = subprocess.run(
        [sys.executable, "-c", _WITHOUT], capture_output=True, text=True, check=False
    )
    assert said.stdout.strip() == "needs them", said.stderr[-2000:]
