"""The settings of the money road: its accounts."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

from dotmac_expenses.contracts import CLAIM_INPUT_VAT_DOMAIN
from dotmac_expenses.settings import claim_input_vat_spec

SETTINGS_DOMAIN: Final = SettingDomain(CLAIM_INPUT_VAT_DOMAIN)


def _account(key: str, label: str) -> SettingSpec[str]:
    return SettingSpec(
        domain=SETTINGS_DOMAIN,
        key=key,
        value_type=SettingValueType("string"),
        default="",
        label=label,
        description="The id of a ledger account.",
    )


OWED_ACCOUNT: Final = _account("claim_liability_account_id", "Owed to staff")
ADVANCE_ACCOUNT: Final = _account("advance_account_id", "Advances to staff")
VAT_ACCOUNT: Final = _account("input_vat_account_id", "VAT to recover on claims")
#: Off (``none``) until the accountant says otherwise.
CLAIM_VAT: Final = claim_input_vat_spec()
# Only a proposal: the file's own account is chosen when it is made (D-339).
PROPOSED_BANK: Final = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="proposed_bank_account_id",
    value_type=SettingValueType("string"),
    default="",
    label="Proposed paying account",
    description="The id of a company bank account.",
)
#: Two approvers, the claimant neither (Michael, 27 December).
SECONDARY_APPROVER: Final[SettingSpec[bool]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="secondary_approver",
    value_type=SettingValueType.boolean,
    default=True,
    label="A secondary approver after the approver",
    description="Claims and advances sent in from now on.",
)
SECONDARY_FROM: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="secondary_approver_from",
    value_type=SettingValueType.integer,
    default=0,
    min_value=0,
    max_value=1_000_000_000,
    label="Secondary approver from this amount",
    description="In the claim's currency. 0: every amount.",
)
#: Off until a company says after how many days.
CLAIM_EXPIRY_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="claim_expiry_days",
    value_type=SettingValueType.integer,
    default=0,
    min_value=0,
    max_value=3650,
    label="A claim waiting for approval expires after",
    description="Days. It goes back to its maker, never approved. 0: never.",
)
register_specs([SECONDARY_APPROVER, SECONDARY_FROM, CLAIM_EXPIRY_DAYS])
register_specs([OWED_ACCOUNT, ADVANCE_ACCOUNT, PROPOSED_BANK, VAT_ACCOUNT, CLAIM_VAT])
