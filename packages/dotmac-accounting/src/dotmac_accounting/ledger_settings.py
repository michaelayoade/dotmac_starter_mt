"""The accounts the opening, year end and currency commands book to."""

from __future__ import annotations

from typing import Any, Final

from dotmac_kernel.settings_models import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

from dotmac_accounting.posting_settings import DOMAIN


def _account(key: str, label: str) -> SettingSpec[str]:
    """A ledger account's id. No platform row answers for a company."""
    return SettingSpec(
        domain=DOMAIN,
        key=key,
        value_type=SettingValueType.string,
        default="",
        label=label,
        inherits=False,
    )


OPENING_ACCOUNT: Final = _account("opening_account", "Opening balances account")
RETAINED_EARNINGS: Final = _account("retained_earnings", "Retained earnings account")
EXCHANGE_DIFFERENCE: Final = _account(
    "exchange_difference", "Currency gain and loss account"
)
REVALUED_ACCOUNTS: Final[SettingSpec[dict[str, Any]]] = SettingSpec(
    domain=DOMAIN,
    key="revalued_accounts",
    value_type=SettingValueType.json,
    default={},
    label="Accounts revalued at month end",
    description=(
        '{"accounts": [ids], "never": [ids]}: revalued beside the accounts that '
        "count as cash; never revalued, and not named at month end."
    ),
    inherits=False,
)

OVER_BUDGET: Final[SettingSpec[str]] = SettingSpec(
    domain=DOMAIN,
    key="over_budget",
    value_type=SettingValueType.string,
    default="warn",
    label="A purchase request over budget",
    description="warn: it goes on with a warning. refuse: it is not taken.",
    allowed={"warn", "refuse"},
)

JOURNAL_FILE_MONTH_OPEN: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="journal_file_month_open",
    value_type=SettingValueType.boolean,
    default=True,
    label="A journal from a file needs an open month",
    description="On: a journal dated in a closed or locked month isn't loaded.",
)

LEDGER_SPECS: Final = (
    JOURNAL_FILE_MONTH_OPEN,
    OVER_BUDGET,
    OPENING_ACCOUNT,
    RETAINED_EARNINGS,
    EXCHANGE_DIFFERENCE,
    REVALUED_ACCOUNTS,
)
register_specs(list(LEDGER_SPECS))

__all__ = [
    "EXCHANGE_DIFFERENCE",
    "JOURNAL_FILE_MONTH_OPEN",
    "LEDGER_SPECS",
    "OPENING_ACCOUNT",
    "OVER_BUDGET",
    "RETAINED_EARNINGS",
    "REVALUED_ACCOUNTS",
]
