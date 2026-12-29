"""Stateful tenant-only manifest for the Party context owner."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any, Final, cast
from uuid import UUID

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.keeping_times import register_same_person
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.modules import LinkRef
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    APP_KEY_GUARD_V1,
    MODULE_DATABASE_ROLES_V1,
    PARTY_PERSON_CATALOG_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.records import RelationSpec
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.web_surfaces import (
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)
from dotmac_kernel.wording import audit_words
from sqlalchemy import select

from dotmac_party import addresses as _addresses  # noqa: F401  (binds the book)
from dotmac_party import identity_captures, new_contact, openers, sign_in_address
from dotmac_party import record_kinds as _record_kinds  # noqa: F401
from dotmac_party import settings as _settings
from dotmac_party.address_scope import AddressScope
from dotmac_party.capability_contracts import CONTRACTS as _ASKED_FOR
from dotmac_party.directory import (
    AUDIT_BRING_BACK,
    AUDIT_CONTACT,
    AUDIT_CREATE,
    AUDIT_MERGE,
    AUDIT_RETIRE,
    MERGE_RIGHT,
    RETIRE_RIGHT,
    kept_party,
)
from dotmac_party.identity import AUDIT_CHANGE, AUDIT_CONSENT, CHECKER_POINT
from dotmac_party.identity_record import IDENTITY
from dotmac_party.lists import (
    DOUBLES,
    LISTS,
    PEOPLE,
    PERSON_PAGE,
    READ,
    RECORD,
    SEE_ALL,
    WAYS,
    WAYS_CHANGE,
    WAYS_READ,
    WORDS,
    company_contacts_seen,
    router,
)
from dotmac_party.models import TENANT_TABLES, CompanyContact
from dotmac_party.openers import (
    CHANGED_POINT,
    CONTACT_ENDED_POINT,
    MERGED_POINT,
    NAMES_POINT,
    OPENERS_POINT,
    RENAMED_POINT,
    RETIRING_POINT,
    ContactChanged,
    ContactEnded,
    Merged,
    Named,
    Opener,
    Renamed,
    Retiring,
    notify_contact_ended,
)

_AUDIT = {
    AUDIT_CREATE: "Person or company added",
    AUDIT_CONTACT: "Person or company changed",
    AUDIT_MERGE: "Merged",
    AUDIT_RETIRE: "Retired",
    AUDIT_BRING_BACK: "Brought back",
    AUDIT_CHANGE: "Identity details changed",
    "party.sign_in.confirmed": "Sign-in confirmed by its owner",
    AUDIT_CONSENT: "Consent for an identity check recorded",
}

_DECLARED: dict[str, Any] = {
    "works_with": ("integration", "template_studio"),
    "contributions": (
        Contribution(
            "integration.capability_contracts", Partner("party", (_ASKED_FOR, {}))
        ),
        # whose a blocked address is, for who may not see everybody (D-1796)
        Contribution("template_studio.blocked_scope", Partner("party", AddressScope())),
    ),
    "code": "party",
    "version": "0.1.0a2",
    "core": False,
    "short_code": "party",
    "migration_prefix": "pt",
    "migration_branch": "party",
    "tables": TENANT_TABLES,
    "requires": (
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        PARTY_PERSON_CATALOG_V1.name,
        TENANT_AUDIT_LOG_V1.name,
        TENANT_SETTINGS_V1.name,
        APP_KEY_GUARD_V1.name,
    ),
    "permissions": (
        PermissionSpec(
            code=WAYS_CHANGE,
            description="Add, verify, change and end their phones and e-mails.",
            default_roles=("admin",),
            opens=(WAYS_READ,),
        ),
        # shown to nobody until somebody is given it on purpose
        PermissionSpec(
            code="party.identity.check",
            description="Check a person's identity number with a provider.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code="party.identity.show",
            description="Show the identity number of a person.",
            default_roles=("party.identity.show",),
            sensitive=True,
        ),
        # the photo shows the number: held by nobody until given, as the number is
        PermissionSpec(
            code="party.identity_capture.show",
            description="Read the identity paper a technician sent.",
            default_roles=("party.identity_capture.show",),
            sensitive=True,
        ),
        PermissionSpec(
            code="party.identity.count",
            description="Count staff by gender: numbers only, never a person.",
            default_roles=("party.identity.count",),
            sensitive=True,
        ),
        PermissionSpec(
            code="party.settings.read",
            description="Read the settings of persons and companies.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code="party.settings.manage",
            description="Change the settings of persons and companies.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=MERGE_RIGHT,
            description="Merge two persons or companies. It cannot be undone.",
            default_roles=("admin",),
            sensitive=True,
        ),
        PermissionSpec(
            code=RETIRE_RIGHT,
            description="Retire a person or company nothing holds, and bring back.",
            default_roles=("admin",),
            sensitive=True,
        ),
        PermissionSpec(
            code=READ,
            description="See persons and companies behind records you may see.",
            default_roles=("agent", "supervisor", "admin"),
        ),
        # Also asked by the application's own list of all persons.
        PermissionSpec(
            code=SEE_ALL,
            description="See every person and company.",
            default_roles=("admin",),
            opens=(READ,),
        ),
        PermissionSpec(
            code=WAYS_READ,
            description="See their phones and e-mails.",
            default_roles=("agent", "supervisor", "admin"),
        ),
    ),
    "datasets": tuple(kind.data for kind in LISTS),
    "lists": tuple(kind.declared.spec for kind in LISTS),
    "records": (RECORD,),
    # what was merged into this one: opened as a record, with its own lists
    "relations": (
        RelationSpec(
            "earlier_records",
            T("party.earlier_record", "Earlier record of this person"),
            of="party",
            list_code="party.party",
            filter="merged_into",
        ),
    ),
    "column_catalogues": tuple(kind.declared.catalogue for kind in LISTS),
    "web_surfaces": (
        WebSurfaceContribution(
            code="staff",
            facet="staff_admin",
            routers=(router,),
            navigation=tuple(
                WebNavItem(
                    code=kind.data.code,
                    region="primary",
                    label=None,
                    route_name=kind.declared.spec.route,
                    order=order,
                )
                for order, kind in ((20, PEOPLE), (21, DOUBLES))
            ),
            pages=(
                *(
                    WebPage(kind.declared.spec.route, heading)
                    for kind, heading in (
                        (PEOPLE, T("party.many", "Persons and companies")),
                        (WAYS, T("party.way.many", "Phones and e-mails")),
                        (DOUBLES, T("party.double.many", "Possible doubles")),
                    )
                ),
                WebPage(PERSON_PAGE, T("party.one", "Person or company")),
            ),
            supported_ui_contract_versions=frozenset({1}),
        ),
    ),
    "audit_actions": tuple(_AUDIT),
    "words": (*audit_words(_AUDIT), *WORDS),
    "setting_domains": ("party",),
    "link_purposes": sign_in_address.PURPOSES,
    "settings_pages": (
        SettingsPageSpec(
            code="party.general",
            title=T("party.settings", "Persons and companies"),
            group="party",
            fields=(
                SettingsField(
                    "party", "identity.consent_required", "switch", section="identity"
                ),
                *(
                    SettingsField("party", spec.key, "number", section="codes")
                    for spec in _settings.ADDRESS_CODES
                ),
                SettingsField(
                    "party", "address.code_phone_channel", "text", section="codes"
                ),
                SettingsField("party", "address.ask_days", "number", section="codes"),
                *(
                    SettingsField(
                        "auth",
                        spec.key,
                        "switch" if spec.key.endswith("_fact") else "number",
                        section="sign_in",
                    )
                    for purpose in sign_in_address.PURPOSES
                    for spec in purpose.settings()
                ),
            ),
            sections=(
                SettingsSection("identity", T("party.settings.identity", "Identity")),
                SettingsSection(
                    "codes", T("party.settings.codes", "Codes to a new address")
                ),
                SettingsSection(
                    "sign_in",
                    T("party.settings.sign_in", "Questions about a portal sign-in"),
                ),
            ),
            search=("identity", "consent"),
            read="party.settings.read",
            manage="party.settings.manage",
        ),
    ),
    "settings_groups": (
        SettingsGroup("party", T("party.settings.group", "Persons"), order=21),
    ),
    "links": (LinkRef("dotmac_party.capabilities:module", ("party", "integration")),),
    "extension_points": (
        # asking the integrator, where it runs
        ExtensionPoint(
            CHECKER_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            # what a check said is about the person's own identity record, and is
            # shown under that record's rights only
            asks=(
                Ask("ask", when="save", writes=True, shown="nothing"),
                Ask("check_of", when="save", shown="asker:party.party_identity"),
                Ask(
                    "forgotten_check_of",
                    when="save",
                    shown="asker:party.party_identity",
                ),
                Ask("confirm", when="save", writes=True, shown="nothing"),
            ),
        ),
        ExtensionPoint(
            identity_captures.VISIT_GATE_POINT,
            Partner,
            asks=(Ask("target", when="save", shown="nothing"),),
        ),
        ExtensionPoint(
            OPENERS_POINT,
            Opener,
            asks=(),
            shown="own_right",
            names={
                "read_right": "right",
                "change_right": "right",
                "identity_right": "right",
                "table": "table",
                "party_column": "column",
                "state_column": "column",
            },
        ),
        ExtensionPoint(
            NAMES_POINT,
            Named,
            asks=(),
            # names only, under the right of Party's list
            shown="asker:party.party",
            names={
                "table": "table",
                "party_column": "column",
                "state_column": "column",
            },
        ),
        ExtensionPoint(
            RENAMED_POINT,
            Renamed,
            asks=(Ask("run", when="save", writes=True, shown="nothing"),),
        ),
        ExtensionPoint(
            CHANGED_POINT,
            ContactChanged,
            asks=(Ask("run", when="save", writes=True, shown="nothing"),),
        ),
        ExtensionPoint(
            MERGED_POINT,
            Merged,
            asks=(Ask("run", when="save", writes=True, shown="nothing"),),
        ),
        # a guard: still asked where the module that answers is switched off
        ExtensionPoint(
            RETIRING_POINT,
            Retiring,
            absent=Absence.STILL_ASKED,
            # what still stands on this person, as words and counts, in the
            # refusal to who retires them
            asks=(Ask("run", when="save", shown="asker:party.party"),),
        ),
        ExtensionPoint(
            CONTACT_ENDED_POINT,
            ContactEnded,
            asks=(Ask("run", when="save", writes=True, shown="nothing"),),
        ),
    ),
}


def _change_company_contact(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """The row; and when the person's last active contact at that company ends,
    whoever gave something through it is told."""
    contact = ctx.db.get(CompanyContact, record_id)
    if contact is None or contact.tenant_id != ctx.tenant_id:
        raise ActionRefused(_GONE)
    # two ends at the same moment would each still see the other's row
    ctx.db.execute(
        select(Party.id)
        .where(Party.tenant_id == ctx.tenant_id, Party.id == contact.person_party_id)
        .with_for_update()
    )
    ctx.db.refresh(contact)
    was = contact.active
    for name, value in values.items():
        setattr(contact, name, value)
    ctx.db.flush()
    stands = select(CompanyContact.id).where(
        CompanyContact.tenant_id == ctx.tenant_id,
        CompanyContact.company_party_id == contact.company_party_id,
        CompanyContact.person_party_id == contact.person_party_id,
        CompanyContact.active.is_(True),
    )
    if was and not contact.active and ctx.db.scalar(stands.limit(1)) is None:
        notify_contact_ended(
            ctx.db,
            ctx.tenant_id,
            contact.company_party_id,
            contact.person_party_id,
        )


_GONE: Final = T("party.company_contact.gone", "This contact was not found")

_MADE = module_manifest(
    resource(
        cast(Any, CompanyContact),
        create=new_contact.create,
        ask=new_contact.ASK,
        refusals=new_contact.REFUSALS,
        # likely doubles are looked for among what the person may see
        asks_rights=openers.opening_rights,
        change=_change_company_contact,
        sees_all=SEE_ALL,
        own=company_contacts_seen,
    ),
    IDENTITY,
    identity_captures.CAPTURES,
    **_DECLARED,
)
# one staff surface: the company contacts' pages join the module's own
_own, _added = _MADE.web_surfaces
# a legal hold follows a merged record
register_same_person(kept_party)

module = replace(
    _MADE,
    web_surfaces=(
        replace(
            _own,
            routers=(*_own.routers, *_added.routers),
            navigation=(*_own.navigation, *_added.navigation),
            pages=(*_own.pages, *_added.pages),
        ),
    ),
)

identity_captures.wire()

__all__ = ["module"]
