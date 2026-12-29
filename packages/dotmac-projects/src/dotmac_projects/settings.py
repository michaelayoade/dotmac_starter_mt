"""Choices of the projects module."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

PROJECTS_DOMAIN: Final = SettingDomain("projects")

VISIT_FINISHES_TASK: Final[SettingSpec[bool]] = SettingSpec(
    domain=PROJECTS_DOMAIN,
    key="visit.finishes_step",
    value_type=SettingValueType("boolean"),
    default=True,
    label="A finished visit finishes the step that asked for it",
    description="Off: a person marks the step done.",
)
TELL_DEADLINES: Final[SettingSpec[bool]] = SettingSpec(
    domain=PROJECTS_DOMAIN,
    key="deadline.tell",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Tell when a deadline passes",
    description="The task's holder, else the project's owner, is told once.",
)
DEADLINE_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=PROJECTS_DOMAIN,
    key="deadline.days_back",
    value_type=SettingValueType("integer"),
    default=7,
    min_value=1,
    max_value=90,
    label="Say nothing of a deadline passed longer ago than, days",
)
CUSTOMERS_SEE: Final[SettingSpec[bool]] = SettingSpec(
    domain=PROJECTS_DOMAIN,
    key="portal.customers_see",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Customers see their projects",
    description="Projects marked for it: stages, marked files. Never cost or hours.",
)
SHOW_SOLD: Final[SettingSpec[bool]] = SettingSpec(
    domain=PROJECTS_DOMAIN,
    key="sold.shown_to_customer",
    value_type=SettingValueType("boolean"),
    default=False,
    label="The customer sees the stages of a project for what they bought",
    description="Under its type's name. Said on each project, where it can change.",
)
CONTRACTORS_SEE: Final[SettingSpec[bool]] = SettingSpec(
    domain=PROJECTS_DOMAIN,
    key="portal.contractors_see",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Contractors see their projects",
    description=(
        "Projects that name them: what is asked, the days, their own papers and "
        "marked files. Never cost, hours, customer or a person."
    ),
)
register_specs(
    [
        VISIT_FINISHES_TASK,
        TELL_DEADLINES,
        DEADLINE_DAYS,
        CUSTOMERS_SEE,
        SHOW_SOLD,
        CONTRACTORS_SEE,
    ]
)
