"""What a company chooses about performance. Days, limits, scale and the names of
ratings are settings; nothing of them is fixed in the code."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

DOMAIN: Final = SettingDomain("performance")


def _whole(key: str, default: int, low: int, high: int, label: str) -> SettingSpec[int]:
    return SettingSpec(
        domain=DOMAIN,
        key=key,
        value_type=SettingValueType.integer,
        default=default,
        min_value=low,
        max_value=high,
        label=label,
        description=label,
    )


GREEN_AT: Final = _whole(
    "goal_green_at", 100, 1, 1000, "A goal is achieved at this percent of its target"
)
AMBER_AT: Final = _whole(
    "goal_amber_at", 70, 0, 1000, "A goal is on track from this percent of its target"
)


def _yes_no(key: str, label: str) -> SettingSpec[bool]:
    return SettingSpec(
        domain=DOMAIN,
        key=key,
        value_type=SettingValueType.boolean,
        default=False,
        label=label,
        description=label,
    )


#: With two, each of the two knows the other's answer.
FEWEST_AT_LEAST: Final = 3
FEWEST_UNNAMED: Final = _whole(
    "fewest_unnamed_answers",
    3,
    FEWEST_AT_LEAST,
    50,
    "Fewest answers without a name shown together",
)
APPEAL_DAYS: Final = _whole(
    "appeal_days",
    7,
    1,
    90,
    "Days after completion in which an appraisal may be appealed",
)
HIGHEST_SCORE: Final = _whole(
    "highest_score", 5, 1, 100, "The highest score, where a template says none"
)
RATING_NAMES: Final = SettingSpec(
    domain=DOMAIN,
    key="rating_names",
    value_type=SettingValueType.string,
    default="Unacceptable,Needs improvement,Meets expectations,"
    "Exceeds expectations,Outstanding",
    label="Names of the ratings, lowest first, with commas between",
    description="The result's place on the scale gives it one of these names",
)
CALIBRATION: Final = _yes_no(
    "calibration",
    "Appraisals are completed only after the round was compared by HR",
)
SELF_DAYS: Final = _whole(
    "self_days", 14, 1, 366, "Days for the self-assessment, where a round says none"
)
MANAGER_DAYS: Final = _whole(
    "manager_days", 14, 1, 366, "Days for the leader's review after that"
)
FINAL_DAYS: Final = _whole(
    "final_days", 14, 1, 366, "Days for the final talk after that"
)
REMINDER_DAYS: Final = _whole(
    "reminder_days", 3, 0, 60, "Remind this many days before a last day"
)
LOW_SCORE_PLAN: Final = _yes_no(
    "low_score_plan",
    "A low result makes a draft improvement plan for the leader",
)
LOW_SCORE_PERCENT: Final = _whole(
    "low_score_percent", 50, 1, 100, "A result under this percent of the scale is low"
)
SPECS: list[SettingSpec] = [
    GREEN_AT,
    AMBER_AT,
    HIGHEST_SCORE,
    FEWEST_UNNAMED,
    RATING_NAMES,
    CALIBRATION,
    APPEAL_DAYS,
    SELF_DAYS,
    MANAGER_DAYS,
    FINAL_DAYS,
    REMINDER_DAYS,
    LOW_SCORE_PLAN,
    LOW_SCORE_PERCENT,
]

register_specs(SPECS)
