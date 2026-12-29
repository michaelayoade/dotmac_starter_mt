"""The page types' settings, and the job that clears old half-finished pages."""

from __future__ import annotations

from typing import Any, Final

from dotmac_kernel import access_links, account_notices, page_drafts
from dotmac_kernel.cache import Scope, TenantScope
from dotmac_kernel.doctype_resource import SHOW_REASON
from dotmac_kernel.jobs import JobOutcome, JobSpec
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve_value
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy.orm import Session

DOMAIN: Final = SettingDomain("pages")
MANAGE: Final = "staff_workspace.settings.manage"

KEEP_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="draft_keep_days",
    value_type=SettingValueType("integer"),
    default=30,
    label="Days a half-finished page is kept",
    description="After this a step-by-step page starts again.",
    min_value=1,
    max_value=365,
)
register_specs([KEEP_DAYS])


def keep_days(db: Session, tenant_id: Any) -> int:
    return int(str(resolve_value(db, DOMAIN, KEEP_DAYS.key, tenant_id=tenant_id)))


_TITLE = LocalizedText("staff_workspace.settings.title", "Pages")
_GROUP = LocalizedText("staff_workspace.settings.group", "Pages")
_SECTION = LocalizedText("staff_workspace.settings.drafts", "Half-finished work")
_HIDDEN = LocalizedText("staff_workspace.settings.hidden", "Hidden values")
SETTINGS_WORDS: Final = (_TITLE, _GROUP, _SECTION, _HIDDEN)
SETTINGS_GROUP: Final = SettingsGroup("pages", _GROUP, order=56)
SETTINGS_PAGE: Final = SettingsPageSpec(
    code="staff_workspace.pages",
    title=_TITLE,
    group="pages",
    fields=(
        SettingsField(str(DOMAIN), KEEP_DAYS.key, "number", section="drafts"),
        SettingsField(
            str(SHOW_REASON.domain), SHOW_REASON.key, "switch", section="hidden"
        ),
    ),
    sections=(
        SettingsSection("drafts", _SECTION),
        SettingsSection("hidden", _HIDDEN),
    ),
    read=MANAGE,
    manage=MANAGE,
)
PERMISSION: Final = PermissionSpec(
    code=MANAGE,
    description=(
        "Change the settings of pages, also whether a reason is needed to show a"
        " hidden value."
    ),
    default_roles=("admin",),
)


def purge_expired_drafts(
    session: Session, scope: Scope, run_context: Any
) -> JobOutcome:
    purged = 0
    if isinstance(scope, TenantScope):
        now = run_context.started_at
        purged = page_drafts.purge(session, scope.tenant_id, now)
        # the kernel's other daily clean-up: it has no job of its own
        access_links.forget_addresses(session, scope.tenant_id, now)
        account_notices.forget(session, scope.tenant_id, now)
    return JobOutcome(detail=f"cleared {purged}", counters={"cleared": purged})


JOBS: Final[tuple[JobSpec, ...]] = (
    JobSpec(
        code="page_draft_cleanup",
        handler="dotmac_staff_workspace.page_settings:purge_expired_drafts",
        plane="tenant",
        interval_seconds=24 * 3600,
        description="Clear half-finished pages kept longer than the setting says.",
        pausable=False,
    ),
)
