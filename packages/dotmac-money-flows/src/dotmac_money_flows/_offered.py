"""A setting whose page only one variant of this module has.

That variant registers it; an application without it holds no setting nobody can
change, and what it switches is off there."""

from __future__ import annotations

from typing import Any

from dotmac_kernel.settings_resolver import SettingSpec, get_spec


def offered(spec: SettingSpec[Any]) -> bool:
    try:
        get_spec(spec.domain, spec.key)
    except KeyError:
        return False
    return True
