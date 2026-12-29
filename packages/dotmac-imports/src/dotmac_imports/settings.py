"""The settings of the imports module."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

from dotmac_imports.contracts import DEFAULT_MAX_ROWS
from dotmac_imports.values import DATE_ORDERS, DECIMAL_SIGNS

SETTINGS_DOMAIN: Final = SettingDomain("imports")

ATOMIC_MAX_ROWS: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="all_or_nothing.max_rows",
    value_type=SettingValueType("integer"),
    default=300,
    label="Largest file, in rows, that is saved all or nothing",
    description="A larger file is refused.",
    min_value=1,
    max_value=DEFAULT_MAX_ROWS,
)
GOOD_ROWS_MAX_ROWS: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="good_rows.max_rows",
    value_type=SettingValueType("integer"),
    default=5000,
    label="Largest file, in rows, when only the good rows are loaded",
    description="A larger file is refused.",
    min_value=1,
    max_value=DEFAULT_MAX_ROWS,
)
NO_PROGRESS_MINUTES: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="no_progress.after_minutes",
    value_type=SettingValueType("integer"),
    default=10,
    label="Minutes without progress before an import is shown as stuck",
    description="Counted while it is waiting or running.",
    min_value=1,
    max_value=1440,
)
DATE_ORDER: Final[SettingSpec[str]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="values.date_order",
    value_type=SettingValueType("string"),
    default="dmy",
    label="How dates are written in files",
    description="Proposed for each upload; year-month-day is always read.",
    allowed=set(DATE_ORDERS),
)
DECIMAL_SIGN: Final[SettingSpec[str]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="values.decimal_sign",
    value_type=SettingValueType("string"),
    default="point",
    label="Decimal sign in files",
    description="Proposed for each upload.",
    allowed=set(DECIMAL_SIGNS),
)
KEEP_FILE_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="files.keep_days",
    value_type=SettingValueType("integer"),
    default=90,
    label="Days an import's files are kept after it has ended",
    description="Afterwards the file and the rejected rows are gone.",
    min_value=1,
    max_value=3650,
)
UNMATCHED_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="files.unmatched_days",
    value_type=SettingValueType("integer"),
    default=7,
    label="Days an upload that was never matched or checked is kept",
    description="Then it is ended and its file goes.",
    min_value=1,
    max_value=365,
)
UNDO_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="undo.days",
    value_type=SettingValueType("integer"),
    default=90,
    label="Days an import can be taken back (0: no limit)",
    description="Counted from when the import ended.",
    min_value=0,
    max_value=3650,
)
register_specs(
    [
        ATOMIC_MAX_ROWS,
        GOOD_ROWS_MAX_ROWS,
        NO_PROGRESS_MINUTES,
        DATE_ORDER,
        DECIMAL_SIGN,
        KEEP_FILE_DAYS,
        UNMATCHED_DAYS,
        UNDO_DAYS,
    ]
)

__all__ = [
    "ATOMIC_MAX_ROWS",
    "DATE_ORDER",
    "DECIMAL_SIGN",
    "KEEP_FILE_DAYS",
    "GOOD_ROWS_MAX_ROWS",
    "NO_PROGRESS_MINUTES",
    "SETTINGS_DOMAIN",
    "UNDO_DAYS",
    "UNMATCHED_DAYS",
]
