"""``ui_branding`` for tests only.

The kernel still reads it for an application with no brand source, but no module
declares it, so no editor offers it. A test of that reader, or one that needs a
JSON setting, declares it for its own run.
"""

from __future__ import annotations

import pytest
from dotmac_kernel import setting_domains as sd
from dotmac_kernel import settings_resolver as sr
from dotmac_kernel.settings_models import SettingDomain, SettingValueType

SPEC = sr.SettingSpec(
    domain=SettingDomain.branding,
    key="ui_branding",
    value_type=SettingValueType.json,
    default={},
    label="UI branding",
    description="Test declaration of the value the kernel reads.",
)


@pytest.fixture
def ui_branding_spec(monkeypatch: pytest.MonkeyPatch) -> sr.SettingSpec:
    monkeypatch.setitem(sr._REGISTRY, (SPEC.domain, SPEC.key), SPEC)
    # A write also needs the domain declared by someone in this process.
    installed = sd._active_registry
    declared = {
        str(d): installed.owner(str(d)) or "tests"
        for d in (installed.domains() if installed else ())
    }
    declared.setdefault(str(SPEC.domain), "tests")
    monkeypatch.setattr(
        sd,
        "_active_registry",
        sd.SettingDomainRegistry((owner, d) for d, owner in declared.items()),
    )
    return SPEC
