"""Manifest for workforce scheduling and dispatch."""

from collections.abc import Callable
from dataclasses import dataclass

from dotmac_kernel.contributions import (
    Ask,
    Contribution,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT
from dotmac_kernel.modules import LinkRef, ModuleManifest
from dotmac_kernel.notice_road import NOTICE_DECLARATIONS_POINT
from dotmac_kernel.prerequisites import (
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.waiting import TEAM_POINT
from dotmac_kernel.wording import audit_words

from dotmac_workforce import assignment_rules, groups, skill_offers
from dotmac_workforce import record_kinds as _record_kinds
from dotmac_workforce.models import TENANT_TABLES, AssignmentRule
from dotmac_workforce.ports import TEAM_NAMED_POINT, TeamNamed
from dotmac_workforce.records import RESOURCES
from dotmac_workforce.work_team import TEAM


@dataclass(frozen=True)
class _Teams:
    """What inbox_operations asks of whoever keeps teams."""

    members: Callable[..., object]
    choices: Callable[..., object]


@dataclass(frozen=True)
class _Skills:
    """What learning asks of whoever keeps skills."""

    choices: Callable[..., object]
    earned: Callable[..., object]
    withdrawn: Callable[..., object]


module: ModuleManifest = module_manifest(
    *RESOURCES,
    resource(
        AssignmentRule,
        create=assignment_rules.create_rule,
        changes=False,
        ask=assignment_rules.CREATE_ASK,
        actions=assignment_rules.ACTIONS,
        sections=assignment_rules.SECTIONS,
        computed=assignment_rules.COLUMNS,
    ),
    code="workforce",
    version="0.1.0a1",
    core=False,
    permissions=_record_kinds.RIGHTS,
    audit_actions=tuple(assignment_rules.HISTORY),
    words=audit_words(assignment_rules.HISTORY),
    short_code="workforce",
    migration_prefix="wf",
    migration_branch="workforce",
    tables=TENANT_TABLES,
    platform_tables=(),
    works_with=(
        "template_studio",
        "staff_workspace",
        "inbox_operations",
        "learning",
    ),
    contributions=(
        Contribution(TEAM_POINT, TEAM),
        Contribution(
            "learning.skill_earned",
            Partner(
                "workforce.skills",
                _Skills(
                    skill_offers.choices, skill_offers.earned, skill_offers.withdrawn
                ),
            ),
            lets_see=LetsSee(
                ("workforce.workforce_skill.name",),
                "Who sets up a course picks the skill that finishing it earns.",
            ),
        ),
        Contribution(NOTICE_DECLARATIONS_POINT, skill_offers.WAITS),
        Contribution(MESSAGE_TEXTS_POINT, skill_offers.WAITS_TEXT),
        Contribution(
            "inbox_operations.teams",
            Partner("workforce.teams", _Teams(groups.team, groups.team_choices)),
            lets_see=LetsSee(
                ("workforce.workforce_team.name",),
                "Who sets up a queue picks a team, and the queue names it.",
                kept=True,
            ),
        ),
    ),
    extension_points=(
        # who sees: unsaid. What names a team is another module's, told to whoever
        # may switch a team off.
        ExtensionPoint(TEAM_NAMED_POINT, TeamNamed, asks=(Ask("by", when="save"),)),
    ),
    links=(
        LinkRef(
            "dotmac_workforce.notices_link:module", ("workforce", "template_studio")
        ),
    ),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        # The create commands spend the kernel's at-most-once ledger.
        IDEMPOTENCY_LEDGER_V1.name,
    ),
)

__all__ = ["module"]
