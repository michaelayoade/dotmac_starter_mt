"""Phone numbers in international form.

A number typed without a country code takes the company's own. It happens at the
flush, where the company is known; a comparison before that uses
``international`` with the same settings.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from sqlalchemy import event
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import get_history

from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve,
)

PHONE_DOMAIN: Final[SettingDomain] = SettingDomain("phone")

COUNTRY_CODE: Final[SettingSpec[str]] = SettingSpec(
    domain=PHONE_DOMAIN,
    key="country_code",
    value_type=SettingValueType("string"),
    default="",
    label="Phone country code",
    description="Digits, without +. Given to numbers typed without one.",
)
TRUNK_PREFIX: Final[SettingSpec[str]] = SettingSpec(
    domain=PHONE_DOMAIN,
    key="trunk_prefix",
    value_type=SettingValueType("string"),
    default="0",
    label="Phone trunk prefix",
    description="Dropped from a number before the country code is put in front.",
)
register_specs([COUNTRY_CODE, TRUNK_PREFIX])

#: Model class to its phone attributes, filled as kinds are declared.
_FIELDS: dict[type, set[str]] = {}


def international(value: str, country: str, trunk: str) -> str:
    """A cleaned number with its country code; `ValueError` if none is known."""
    if value.startswith("+"):
        return value
    if trunk == "0" and value.startswith("00"):
        number = value[2:]
    else:
        if not country.isdigit():
            raise ValueError("no country code for this number")
        number = country + value.removeprefix(trunk)
    if not 7 <= len(number) <= 15:
        raise ValueError("not a phone number")
    return "+" + number


def with_country(db: Session, tenant_id: UUID, value: str) -> str:
    """``value`` as this company stores it."""
    return international(
        value,
        resolve(db, COUNTRY_CODE, tenant_id=tenant_id).strip(),
        resolve(db, TRUNK_PREFIX, tenant_id=tenant_id).strip(),
    )


def watch(model: type, attribute: str) -> None:
    _FIELDS.setdefault(model, set()).add(attribute)


def _phones(row: object) -> list[str]:
    return [n for model, ns in _FIELDS.items() if isinstance(row, model) for n in ns]


@event.listens_for(Session, "before_flush")
def _internationalise(session: Session, *_: Any) -> None:
    for row in (*session.new, *session.dirty):
        names = [
            n for model, ns in _FIELDS.items() if isinstance(row, model) for n in ns
        ]
        for name in names:
            for value in get_history(row, name).added or ():
                if isinstance(value, str) and not value.startswith("+"):
                    tenant_id: UUID = getattr(row, "tenant_id")  # noqa: B009
                    setattr(row, name, with_country(session, tenant_id, value))


__all__ = [
    "COUNTRY_CODE",
    "PHONE_DOMAIN",
    "TRUNK_PREFIX",
    "international",
    "watch",
    "with_country",
]
