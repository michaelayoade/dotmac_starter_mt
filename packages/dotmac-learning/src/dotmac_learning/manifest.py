"""Tenant-only declaration for learning storage and implemented audit consumers."""

from dotmac_kernel.contributions import (
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.history_rights import history_word
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT
from dotmac_kernel.modules import LinkRef, ModuleManifest
from dotmac_kernel.notice_road import NOTICE_DECLARATIONS_POINT
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    PARTY_PERSON_CATALOG_V1,
    RECORD_REMOVAL_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.retiring import retiring
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import audit_words

from dotmac_learning import record_kinds as _record_kinds
from dotmac_learning.activity_retiring import recount_course
from dotmac_learning.announcement_records import NOTICE as ANNOUNCEMENT_NOTICE
from dotmac_learning.announcement_records import RESOURCES as ANNOUNCEMENTS
from dotmac_learning.announcement_records import TEXTS as ANNOUNCEMENT_TEXTS
from dotmac_learning.attempt_models import ATTEMPT_TABLES
from dotmac_learning.attendance_models import ATTENDANCE_TABLES
from dotmac_learning.curriculum import (
    LESSON_REMOVAL_POINT,
    CurriculumConflict,
    LessonRemoval,
)
from dotmac_learning.curriculum_models import CURRICULUM_TABLES
from dotmac_learning.delivery_models import ANNOUNCEMENT_TABLES, DELIVERY_TABLES
from dotmac_learning.departments import DEPARTMENT_POINT
from dotmac_learning.models import TENANT_TABLES, Activity
from dotmac_learning.participation_models import PARTICIPATION_TABLES, Track
from dotmac_learning.records import (
    ACTIVITY_ASKS,
    MARKS,
    RESOURCES,
    TRACK_ACTIONS,
    TRACK_ASKS,
    TRACK_COURSES,
    change_activity,
    change_track,
    new_activity,
    new_track,
)
from dotmac_learning.skill_points import SKILL_POINT

#: What the change history calls this module's entries.
_AUDIT_WORDS = audit_words(
    {
        "attempt_granted": "Extra attempt granted",
        "question_bank.draft_created": "Draft created",
        "question_bank.question_upserted": "Question saved",
        "question_bank.question_deleted": "Question deleted",
        "question_bank.draft_discarded": "Draft discarded",
        "question_bank.published": "Question bank published",
        "question_bank.version_retired": "Version retired",
        "question_bank.activity_repointed": "Activity moved to another version",
        "question_bank.imported": "Question bank imported",
        "question_bank.import_refused": "Import refused",
        "question_bank.exported": "Question bank exported",
        "announcement.created": "Announcement created",
        "announcement.taken_down": "Announcement taken down",
        "scheduling.update_session": "Class changed",
        "success_queue.acknowledge": "Follow-up acknowledged",
        "success_queue.assign": "Follow-up assigned",
        "success_queue.resolve": "Follow-up resolved",
        "success_queue.message_segment": "Group messaged",
        "question_bank": "Question bank",
        "success_queue_entry": "Follow-up",
        "cohort": "Cohort",
        "class_session": "Class",
        "announcement": "Announcement",
        "activity": "Activity",
    }
)

_ATTENDANCE = T("learning.settings.attendance", "Attendance")

module: ModuleManifest = module_manifest(
    *RESOURCES,
    *ANNOUNCEMENTS,
    resource(
        Activity,
        create=new_activity,
        change=change_activity,
        ask=ACTIVITY_ASKS,
        actions=(MARKS, *retiring(Activity, after=recount_course)),
    ),
    resource(
        Track,
        create=new_track,
        change=change_track,
        ask=TRACK_ASKS,
        actions=(*TRACK_ACTIONS, *retiring(Track, "status")),
        sections=(TRACK_COURSES,),
    ),
    code="learning",
    version="0.1.0a6+dev",
    core=False,
    permissions=_record_kinds.RIGHTS,
    short_code="learning",
    migration_prefix="lr",
    migration_branch="learning",
    tables=(
        *TENANT_TABLES,
        *CURRICULUM_TABLES,
        *PARTICIPATION_TABLES,
        *ATTEMPT_TABLES,
        *DELIVERY_TABLES,
        *ANNOUNCEMENT_TABLES,
        *ATTENDANCE_TABLES,
    ),
    platform_tables=(),
    extension_points=(
        ExtensionPoint(
            LESSON_REMOVAL_POINT,
            LessonRemoval,
            asks=(
                Ask(
                    "run",
                    when="save",
                    shown="nothing",
                    writes=True,
                    refusals=(CurriculumConflict,),
                ),
            ),
        ),
        ExtensionPoint(
            SKILL_POINT,
            Partner,
            asks=(
                Ask("choices", when="save"),
                Ask("earned", when="save", writes=True, shown="nothing"),
                Ask("withdrawn", when="save", writes=True, shown="nothing"),
            ),
        ),
        ExtensionPoint(
            DEPARTMENT_POINT,
            Partner,
            asks=(
                Ask("choices", when="save"),
                Ask("members", when="save"),
                Ask("theirs", when="page"),
            ),
        ),
    ),
    setting_domains=("learning",),
    links=(
        # certificates on "My work", and departments an announcement may be for
        LinkRef("dotmac_learning.people_learning_link:module", ("people", "learning")),
        # lessons in the recycle bin, with their files
        LinkRef("dotmac_learning.bin:module", ("files", "learning", "records")),
    ),
    works_with=("template_studio",),
    contributions=(
        Contribution(NOTICE_DECLARATIONS_POINT, ANNOUNCEMENT_NOTICE),
        *(Contribution(MESSAGE_TEXTS_POINT, t) for t in ANNOUNCEMENT_TEXTS),
    ),
    settings_groups=(
        SettingsGroup("learning", T("learning.settings.title", "Learning"), order=70),
    ),
    settings_pages=(
        SettingsPageSpec(
            code="learning.attendance",
            title=_ATTENDANCE,
            group="learning",
            fields=(
                SettingsField(
                    "learning",
                    "confirm_own_attendance",
                    "switch",
                    section="attendance",
                ),
            ),
            sections=(SettingsSection("attendance", _ATTENDANCE),),
            read="learning.certificate.change",
            manage="learning.certificate.change",
        ),
    ),
    words=_AUDIT_WORDS,
    audit_actions=(
        "attempt_granted",
        "question_bank.draft_created",
        "question_bank.question_upserted",
        "question_bank.question_deleted",
        "question_bank.draft_discarded",
        "question_bank.published",
        "question_bank.version_retired",
        "question_bank.activity_repointed",
        "question_bank.imported",
        "question_bank.import_refused",
        "question_bank.exported",
        "announcement.created",
        "announcement.taken_down",
        "scheduling.update_session",
        "success_queue.acknowledge",
        "success_queue.assign",
        "success_queue.resolve",
        "success_queue.message_segment",
    ),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        PARTY_PERSON_CATALOG_V1.name,
        TENANT_AUDIT_LOG_V1.name,
        RECORD_REMOVAL_V1.name,
    ),
)

__all__ = ["module"]

# the words this module's history lines are written under, and their records
history_word("announcement", "learning_announcement")
history_word("class_session", "learning_session")
history_word("cohort", "learning_class")
history_word("activity", "learning_activity")
history_word("success_queue_entry", "learner_follow_up")
