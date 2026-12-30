"""The link ``party_identity_check``: the identity check this module owns,
asked through the integrator, and its contract for the app
(``install_capability_registry``). Party itself runs without
``dotmac-integration``: asking is then refused and a number is "Not checked".

Who may ask, the consent and whose answer may be accepted stay in
``dotmac_party.identity``; this file asks no right.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_integration import checks
from dotmac_integration.capability_registry import (
    CapabilityContract,
    CapabilityOwner,
)
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
)
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy.orm import Session

from dotmac_party.contracts import PartyInvariantError
from dotmac_party.identity import CHECK_LINK, CHECKER_POINT

IDENTITY_CHECK: Final = "identity.check.v1"

_TEXT: Final = {"type": "string"}
ASK_ON: Final = SettingSpec(
    domain=SettingDomain(CHECK_LINK),
    key="ask",
    value_type=SettingValueType("boolean"),
    default=True,
    label="Ask identity checks",
    description="Off: no new check is asked. Earlier answers are still read.",
)
register_specs([ASK_ON])


def identity_check_contract(application: str) -> CapabilityContract:
    """``application`` is the composing app's own key."""
    return CapabilityContract(
        capability_id=IDENTITY_CHECK,
        owner=CapabilityOwner(application, "party"),
        summary="Whether an identity number fits a name and date of birth.",
        command_schema={
            "type": "object",
            "properties": {
                "number": _TEXT,
                "first_name": _TEXT,
                "last_name": _TEXT,
                "date_of_birth": _TEXT,
            },
            "required": ["number"],
            "additionalProperties": False,
        },
        observation_schema={
            "type": "object",
            "properties": {
                "matches": {
                    "type": "object",
                    "additionalProperties": {"type": "boolean"},
                }
            },
            "required": ["matches"],
            "additionalProperties": False,
        },
    )


def _subject(party_id: UUID) -> checks.Subject:
    return checks.Subject("person", str(party_id), "identity_number")


class _Checker:
    def ask(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        party_id: UUID,
        number: str,
        details: dict[str, str],
        asked_by: UUID,
        consent_on: date | None,
        consent_how: str,
    ) -> UUID:
        try:
            return checks.ask(
                db,
                tenant_id=tenant_id,
                capability_id=IDENTITY_CHECK,
                subject=_subject(party_id),
                number=number,
                details=details,
                asked_by=asked_by,
                consent=None
                if consent_on is None
                else checks.Consent(consent_on, consent_how),
            )
        except checks.CheckRefused as refused:
            raise PartyInvariantError(str(refused)) from None

    def check_of(
        self, db: Session, *, tenant_id: UUID, party_id: UUID, number: str
    ) -> Any:
        return checks.check_of(
            db,
            tenant_id=tenant_id,
            capability_id=IDENTITY_CHECK,
            subject=_subject(party_id),
            number=number,
        )

    def forgotten_check_of(
        self, db: Session, *, tenant_id: UUID, party_id: UUID, since: datetime
    ) -> Any:
        return checks.forgotten_check_of(
            db,
            tenant_id=tenant_id,
            capability_id=IDENTITY_CHECK,
            subject=_subject(party_id),
            since=since,
        )

    def confirm(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        check_id: UUID,
        actor: UUID,
        reason: str,
    ) -> None:
        try:
            checks.confirm(
                db,
                tenant_id=tenant_id,
                check_id=check_id,
                actor_party_id=actor,
                reason=reason,
            )
        except checks.CheckRefused as refused:
            raise PartyInvariantError(str(refused)) from None


_PAGE = LocalizedText("party_identity_check.settings", "Identity checks")

module = ModuleManifest(
    code="party_identity_check",
    words=(_PAGE,),
    settings_pages=(
        SettingsPageSpec(
            code="party_identity_check.link",
            title=_PAGE,
            group="party",
            fields=(SettingsField(CHECK_LINK, ASK_ON.key, "switch", section="link"),),
            sections=(SettingsSection("link", _PAGE),),
            read="party.settings.read",
            manage="party.settings.manage",
        ),
    ),
    setting_domains=(CHECK_LINK,),
    version="0.1.0a1",
    core=False,
    joins=("party", "integration"),
    job_package="dotmac_party",
    effects=("sends_outside",),
    switch=ASK_ON,
    replaces="party asked identity checks where a connection offered one",
    contributions=(Contribution(CHECKER_POINT, Partner(CHECK_LINK, _Checker())),),
)

__all__ = ["IDENTITY_CHECK", "identity_check_contract", "module"]
