"""How many sign-in tries an account gets, and how long it then waits.

Both are a company's settings with a floor: they can't be switched off, and an
installation's own stricter numbers still hold (the stricter of the two is used).
"""

from __future__ import annotations

from typing import Final
from uuid import UUID

from sqlalchemy.orm import Session

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve

TRIES: Final = SettingSpec[int](
    domain=SettingDomain.auth,
    key="password_attempts",
    value_type=SettingValueType.integer,
    default=10,
    min_value=3,
    max_value=10,
    label="Sign-in tries before a wait",
    description="Sign-in tries before a wait",
)
WAIT_MINUTES: Final = SettingSpec[int](
    domain=SettingDomain.auth,
    key="password_wait_minutes",
    value_type=SettingValueType.integer,
    default=15,
    min_value=15,
    max_value=1440,
    label="Wait after too many tries (minutes)",
    description="Wait after too many tries (minutes)",
)
register_specs([TRIES, WAIT_MINUTES])


def account_numbers(db: Session, tenant_id: UUID) -> tuple[int, int]:
    """``(tries, seconds to wait)`` of this company."""
    return (
        resolve(db, TRIES, tenant_id=tenant_id),
        resolve(db, WAIT_MINUTES, tenant_id=tenant_id) * 60,
    )


__all__ = ["TRIES", "WAIT_MINUTES", "account_numbers"]
