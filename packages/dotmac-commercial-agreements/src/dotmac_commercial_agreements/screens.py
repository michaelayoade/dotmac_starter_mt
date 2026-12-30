"""The module with its screens, for an app with organisations: the staff list
of signed agreements and the customer's signing pages. An app with only a
control plane composes ``manifest.module`` and has neither."""

from __future__ import annotations

from dataclasses import fields

from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT
from dotmac_kernel.modules import Contribution, LinkRef
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.records import RelationSpec
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import (
    LocalizedText,
)
from dotmac_kernel.wording import audit_words
from dotmac_template_studio import NOTICE_POINT

from dotmac_commercial_agreements import contract_days
from dotmac_commercial_agreements.contract_link import SIGN
from dotmac_commercial_agreements.contracts import (
    CHANGE,
    CONTRACT,
    CONTRACT_RESOURCES,
    SELF,
    SERVICES,
    TEXT_WORDS,
    VERSION,
    wire_steps,
)
from dotmac_commercial_agreements.definitions import SIGNED, wire
from dotmac_commercial_agreements.manifest import module as core
from dotmac_commercial_agreements.web import install_signing
from dotmac_commercial_agreements.words import WORDS

_declared = {f.name: getattr(core, f.name) for f in fields(core) if f.init}
# the signing pages are there only with the customers' portal (`signing_link`)
_declared["links"] = (
    *core.links,
    LinkRef(
        "dotmac_commercial_agreements.signing_link:module",
        ("commercial_agreements", "portal_signin_customer"),
    ),
)
# expiry is the control plane's: this app holds no such agreements
_declared["jobs"] = (
    JobSpec(
        code="commercial_agreements.contract_days",
        handler="dotmac_commercial_agreements.contract_days:job",
        plane=ModulePlane.TENANT,
        interval_seconds=86400,
        permissions=(CHANGE,),
        description="Renew and end contracts, and remind staff of what is near.",
    ),
)
# like signed agreements: held by nobody until somebody is given them
_declared["permissions"] = (
    *core.permissions,
    *(
        PermissionSpec(
            code=f"commercial_agreements.{what}.{does}",
            description=f"{verb} {said}.",
            default_roles=(f"commercial_agreements.{what}.{does}",),
            sensitive=True,
        )
        for what, said in (
            ("contract", "customer contracts"),
            ("contract_service", "the services under contracts"),
            ("contract_version", "contract versions"),
            ("contract_wording", "reusable contract wordings"),
        )
        for does, verb in (("read", "See"), ("change", "Add and change"))
    ),
)
_declared["permissions"] = (
    *_declared["permissions"],
    PermissionSpec(
        code=SELF,
        description="The customer's own notice; give it to no member of staff.",
        default_roles=(SELF,),
        sensitive=True,
    ),
)
_declared["dependencies"] = (*core.dependencies, "template_studio")
_declared["works_with"] = (*core.works_with, "customers", "subscriptions")
_declared["link_purposes"] = (SIGN,)
_declared["contributions"] = (
    *core.contributions,
    *(Contribution(NOTICE_POINT, one) for one in contract_days.NOTICES),
    *(Contribution(MESSAGE_TEXTS_POINT, one) for one in contract_days.TEXTS),
)
_declared["setting_domains"] = ("commercial_agreements",)
# the page's group, declared here too: sales need not be installed
_declared["settings_groups"] = (
    *core.settings_groups,
    SettingsGroup(
        "sales",
        LocalizedText("commercial_agreements.settings.group", "Sales"),
        order=30,
    ),
)
#: The acts each of these settings checks (`SettingsField.checks`); ``()``: a
#: working choice. A key not named here has not been judged, and is reported.
_SETTING_CHECKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "contract_reminder_days": (),
    "contract_auto_renewal": (),
    "contract_customer_notice_days": (),
    "contract_told_in_time_days": (),
}

_declared["settings_pages"] = (
    SettingsPageSpec(
        code="commercial_agreements.contracts",
        title=LocalizedText("commercial_agreements.settings", "Customer contracts"),
        group="sales",
        fields=(
            *(
                SettingsField(
                    "commercial_agreements",
                    key,
                    widget,
                    section="contracts",
                    checks=_SETTING_CHECKS.get(key),
                )
                for key, widget in (
                    ("contract_reminder_days", "number"),
                    ("contract_auto_renewal", "switch"),
                    ("contract_customer_notice_days", "number"),
                    ("contract_told_in_time_days", "number"),
                )
            ),
        ),
        sections=(
            SettingsSection(
                "contracts",
                LocalizedText("commercial_agreements.settings.contracts", "Contracts"),
            ),
        ),
        search=("contract",),
        read="commercial_agreements.contract.read",
        manage="commercial_agreements.contract.change",
    ),
    SettingsPageSpec(
        code="commercial_agreements.link",
        title=LocalizedText(
            "commercial_agreements.settings.link", "Contract signing link"
        ),
        group="sales",
        fields=tuple(
            SettingsField(
                "auth",
                spec.key,
                "number",
                section="link",
                checks=(),
            )
            for spec in SIGN.settings()
        ),
        sections=(
            SettingsSection(
                "link",
                LocalizedText("commercial_agreements.settings.link_section", "Link"),
            ),
        ),
        search=("sign", "link"),
        read="commercial_agreements.contract.read",
        manage="commercial_agreements.contract.change",
    ),
)
_declared["words"] = (
    *core.words,
    *WORDS,
    *TEXT_WORDS,
    *audit_words(
        {
            "commercial_agreement.signed": "Signed",
            "commercial_agreement.signature_withdrawn": "Withdrawn",
        }
    ),
)
_declared["audit_actions"] = (
    *core.audit_actions,
    "commercial_agreement.signed",
    "commercial_agreement.signature_withdrawn",
)

_declared["relations"] = (
    *core.relations,
    # Said here once: what a customer shows of signed agreements.
    RelationSpec(
        key="signed_agreements",
        label=LocalizedText(
            "commercial_agreements.relation.signed", "Signed agreements"
        ),
        of="customer",
        list_code=SIGNED.kind.declared.spec.code,
        filter="customer",
    ),
    RelationSpec(
        key="contracts",
        label=LocalizedText("commercial_agreements.relation.contracts", "Contracts"),
        of="customer",
        list_code=CONTRACT.kind.declared.spec.code,
        filter="customer",
    ),
    RelationSpec(
        key="contract_services",
        label=LocalizedText("commercial_agreements.relation.services", "Services"),
        of="customer_contract",
        list_code=SERVICES.kind.declared.spec.code,
        filter="contract_id",
    ),
    RelationSpec(
        key="contract_versions",
        label=LocalizedText("commercial_agreements.relation.versions", "Versions"),
        of="customer_contract",
        list_code=VERSION.kind.declared.spec.code,
        filter="contract_id",
    ),
)

module = module_manifest(SIGNED, *CONTRACT_RESOURCES, **_declared)
wire()
wire_steps(module)

__all__ = ["install_signing", "module"]
