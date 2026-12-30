"""What a company chooses about leave."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

DOMAIN: Final = SettingDomain("people")

LEAVE_AFTER_MONTHS: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="leave_after_months",
    value_type=SettingValueType.integer,
    default=0,
    min_value=0,
    max_value=60,
    label="Months of service before leave",
    description="Months of service before leave",
)
GRIEVANCE_MATTERS: Final[SettingSpec[str]] = SettingSpec(
    domain=DOMAIN,
    key="grievance_matters",
    value_type=SettingValueType.string,
    default=(
        "Pay; Working conditions; Conduct of a colleague; "
        "Treatment by a manager; Harassment or discrimination; Other"
    ),
    label="Matters a grievance can be about",
    description="Separated by semicolons; the person chooses one.",
)
RECRUITING: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="recruitment",
    value_type=SettingValueType.boolean,
    default=False,
    label="Recruit for job openings",
    description="Recruit for job openings",
)
RECRUITMENT_KEPT_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="recruitment_kept_days",
    value_type=SettingValueType.integer,
    default=180,
    min_value=30,
    max_value=3650,
    label="Days applications are seen after an opening closes",
    description="After that nobody who recruits sees them.",
)
RECRUITMENT_OFFER_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="recruitment_offer_days",
    value_type=SettingValueType.integer,
    default=14,
    min_value=1,
    max_value=180,
    label="Days an offer waits for an answer",
    description="Used where the offer says no day of its own.",
)
RECRUITMENT_PER_ADDRESS: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="recruitment_per_address",
    value_type=SettingValueType.integer,
    default=3,
    min_value=1,
    max_value=20,
    label="Applications from one e-mail address for one opening",
    description="Applications from one e-mail address for one opening",
)
ROLES_BEFORE_START: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="roles_before_start",
    value_type=SettingValueType.boolean,
    default=False,
    label="Give a job's roles before the start day",
    description="Off: a confirmation made earlier takes effect on the start day.",
)
RECRUITMENT_LINK: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="recruitment_link",
    value_type=SettingValueType.boolean,
    default=False,
    label="Give applicants a link to their application",
    description="A code to their address opens it: how it stands, and their offer.",
)
RECRUITMENT_FILE_MB: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="recruitment_file_mb",
    value_type=SettingValueType.integer,
    default=5,
    min_value=1,
    max_value=20,
    label="Largest file with an application (MB)",
    description="Largest file with an application (MB)",
)
RECRUITMENT_PER_VISITOR: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="recruitment_per_visitor",
    value_type=SettingValueType.integer,
    default=5,
    min_value=1,
    max_value=100,
    label="Applications one visitor sends to an opening in a day",
    description="Applications one visitor sends to an opening in a day",
)
RECRUITMENT_PUBLIC: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="recruitment_public",
    value_type=SettingValueType.boolean,
    default=False,
    label="Take applications on a public page",
    description="Anybody can then apply to an opening that was put on the page.",
)
RECRUITMENT_PER_DAY: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="recruitment_per_day",
    value_type=SettingValueType.integer,
    default=50,
    min_value=1,
    max_value=1000,
    label="Applications for one opening in a day, from the public page",
    description="Applications for one opening in a day, from the public page",
)
ASK_LOCATION: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="check_in_location",
    value_type=SettingValueType.boolean,
    default=False,
    label="Note where staff check in and out",
    description="Note where staff check in and out",
)
NIGHT_HOURS: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="night_checkout_hours",
    value_type=SettingValueType.integer,
    default=16,
    min_value=1,
    max_value=24,
    label="Longest stretch from checking in to checking out, in hours",
    description="Later than that 'Check out' no longer closes yesterday, and a "
    "correction that would make a longer stretch is refused",
)
PROPOSE_ABSENCES: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="propose_absences",
    value_type=SettingValueType.boolean,
    default=False,
    label="Propose an absence for a working day with nothing noted",
    description="Propose an absence for a working day with nothing noted",
)
HOURS_COUNT: Final[SettingSpec[str]] = SettingSpec(
    domain=DOMAIN,
    key="hours_that_count",
    value_type=SettingValueType.string,
    default="attended",
    label="Hours that count for pay: attended, planned or within_shift",
    description="Hours that count for pay: attended, planned or within_shift",
    allowed={"attended", "planned", "within_shift"},
)
TELL_LEAVE: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="tell_leave_decision",
    value_type=SettingValueType.boolean,
    default=True,
    label="Tell each person by e-mail when their leave is decided",
    description="Tell each person by e-mail when their leave is decided",
)
TELL_NOTICE: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="tell_manager_of_notice",
    value_type=SettingValueType.boolean,
    default=True,
    label="Tell the manager by e-mail when notice is given or taken back",
    description="Tell the manager by e-mail when notice is given or taken back",
)
TELL_HANDOVER: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="tell_handover",
    value_type=SettingValueType.boolean,
    default=True,
    label="Tell a colleague by e-mail when a leaver's work is handed to them",
    description="Tell a colleague by e-mail when a leaver's work is handed to them",
)
WAIT_FOR_RETURN: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="leaving_waits_for_return",
    value_type=SettingValueType.boolean,
    default=False,
    label="Ending an employment waits until what they hold is handed back",
    description="Off: it can be ended, and the list says what is still out.",
)
MAIL_PAYSLIPS: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="mail_payslips",
    value_type=SettingValueType.boolean,
    default=False,
    label="E-mail payslips to confirmed addresses",
)


PAYSLIP_LINK_TRIES: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="payslip_link_wrong_tries",
    value_type=SettingValueType.integer,
    default=10,
    min_value=3,
    max_value=50,
    label="Wrong tries at a person's payslip links before only HR opens them",
)


GREETING_LATE_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="greetings_late_days",
    value_type=SettingValueType.integer,
    default=1,
    min_value=0,
    max_value=31,
    label="Days after its day a missed greeting is still sent",
)


ENCASH_DAYS_A_YEAR: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="leave_paid_days_a_year",
    value_type=SettingValueType.integer,
    default=0,
    min_value=0,
    max_value=366,
    label="Leave days a person may be paid while employed, a year (0 is none)",
)
ENCASH_DAYS_KEPT: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="leave_paid_days_kept",
    value_type=SettingValueType.integer,
    default=0,
    min_value=0,
    max_value=366,
    label="Leave days that must remain after days are paid",
)


def _date_days(code: str, default: str, what: str) -> SettingSpec[str]:
    words = f"{what}: days before (commas between; 0 is the day; empty is never)"
    return SettingSpec(
        domain=DOMAIN,
        key=f"{code}_days",
        value_type=SettingValueType.string,
        default=default,
        label=words,
        description=words,
    )


DATE_DAYS: Final = {
    code: _date_days(code, default, what)
    for code, default, what in (
        ("birthday", "1,0", "Birthdays"),
        ("anniversary", "0", "Work anniversaries"),
        ("probation", "14,7,0", "Probation ending"),
        ("contract", "30,14,7", "Contract ending"),
        ("qualification", "60,30,7", "Certificate ending"),
        ("welcome", "0", "Welcome"),
        ("case_reminder", "2,0", "Answer to a case still awaited"),
    )
}

#: Off until the company decides that somebody without a sign-in may read their
#: own final papers.
FINAL_PAPERS_BY_LINK: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="final_papers_by_link",
    value_type=SettingValueType.boolean,
    default=False,
    label="Send leavers a link to their last payslip and letters",
    description="Send leavers a link to their last payslip and letters",
)
FINAL_PAPERS_ADDRESS: Final[SettingSpec[str]] = SettingSpec(
    domain=DOMAIN,
    key="final_papers_address",
    value_type=SettingValueType.string,
    default="",
    label="Web address the link opens at (https://...)",
    description="Web address the link opens at (https://...)",
)
COMPANY_MAIL_DOMAINS: Final[SettingSpec[str]] = SettingSpec(
    domain=DOMAIN,
    key="company_mail_domains",
    value_type=SettingValueType.string,
    default="",
    label="The company's mail domains, never used after somebody leaves",
    description="The company's mail domains, never used after somebody leaves",
)


SECOND_PERSON_OWN: Final = SettingSpec(
    domain=DOMAIN,
    key="second_person_for_own",
    value_type=SettingValueType.boolean,
    default=False,
    label="Somebody else decides your own requests and records",
)

CASE_ANSWER_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="case_answer_days",
    value_type=SettingValueType.integer,
    default=5,
    min_value=0,
    max_value=60,
    label="Days a person has to answer a case before it is decided",
    description="0: a case may be decided without waiting",
)

HANDBOOK_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="handbook_reminder_days",
    value_type=SettingValueType.integer,
    default=7,
    min_value=0,
    max_value=90,
    label="Days between reminders to read the handbook",
    description="0: nobody is reminded",
)

STAFF_SHARE_LEFT_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="staff_share_left_days",
    value_type=SettingValueType.integer,
    default=30,
    min_value=0,
    max_value=366,
    label="Days a leaver's name and e-mail stay on the list another app reads",
)

TRAINING_SKILLS: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="skills_from_training",
    value_type=SettingValueType.boolean,
    default=False,
    label="A finished training gives the skill named after the course",
    description="The work skill whose code is the course's short name",
)
TRAINING_LEVEL: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="skill_level_from_training",
    value_type=SettingValueType.integer,
    default=1,
    min_value=1,
    max_value=5,
    label="Level of a skill given by training",
    description="1 to 5",
)

EVENT_REMINDER_DAYS: Final[SettingSpec[str]] = SettingSpec(
    domain=DOMAIN,
    key="event_reminder_days",
    value_type=SettingValueType.string,
    default="1",
    label="Days before a company event that people are reminded (empty: never)",
    description="Several: 7,1",
)

ARRIVAL_DISTANCE: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="check_in_distance_metres",
    value_type=SettingValueType.integer,
    default=0,
    min_value=0,
    max_value=50000,
    label="Metres from the work place within which a check is not noted",
    description="0: nothing is compared. Needs the position to be asked.",
)

#: Everybody on the staff holds it; what they see is the setting below.
SEE_AWAY: Final = "people.who_is_away.read"

COLLEAGUES_SEE_AWAY: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="leave_colleagues_see_who_is_away",
    value_type=SettingValueType.boolean,
    default=False,
    label="Colleagues see who is away",
    description="Name and days only. Never the kind of leave or the reason.",
)

SPECS: Final = (
    COLLEAGUES_SEE_AWAY,
    GRIEVANCE_MATTERS,
    RECRUITING,
    RECRUITMENT_KEPT_DAYS,
    RECRUITMENT_OFFER_DAYS,
    RECRUITMENT_PER_ADDRESS,
    RECRUITMENT_PUBLIC,
    RECRUITMENT_LINK,
    RECRUITMENT_PER_VISITOR,
    RECRUITMENT_FILE_MB,
    RECRUITMENT_PER_DAY,
    ROLES_BEFORE_START,
    ARRIVAL_DISTANCE,
    EVENT_REMINDER_DAYS,
    TRAINING_SKILLS,
    TRAINING_LEVEL,
    HANDBOOK_DAYS,
    STAFF_SHARE_LEFT_DAYS,
    CASE_ANSWER_DAYS,
    FINAL_PAPERS_BY_LINK,
    FINAL_PAPERS_ADDRESS,
    COMPANY_MAIL_DOMAINS,
    LEAVE_AFTER_MONTHS,
    ASK_LOCATION,
    NIGHT_HOURS,
    PROPOSE_ABSENCES,
    HOURS_COUNT,
    TELL_LEAVE,
    TELL_NOTICE,
    TELL_HANDOVER,
    WAIT_FOR_RETURN,
    MAIL_PAYSLIPS,
    PAYSLIP_LINK_TRIES,
    ENCASH_DAYS_A_YEAR,
    ENCASH_DAYS_KEPT,
    SECOND_PERSON_OWN,
    *DATE_DAYS.values(),
    GREETING_LATE_DAYS,
)
register_specs(list(SPECS))
