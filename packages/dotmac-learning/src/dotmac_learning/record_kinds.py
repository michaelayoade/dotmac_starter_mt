"""The definitions of learning's records. Its commands write them; this says
what each is and how it ends. An empty part is not said yet, for its owner."""

from __future__ import annotations

from enum import StrEnum

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    choice,
    day,
    existing,
    flag,
    kept,
    kind,
    removed_only,
    text,
    whole,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_learning.attempt_models import ActivityAttempt
from dotmac_learning.curriculum_models import Question, QuestionBank
from dotmac_learning.delivery_models import SuccessQueueEntry
from dotmac_learning.models import ASSESSMENT_MODES, Activity
from dotmac_learning.participation_models import Enrollment, Track
from dotmac_learning.references import SCORING_POLICIES
from dotmac_learning.tracks import TRACK_GATING_MODES

_WRITTEN = Use.PAGE | Use.CREATE | Use.CHANGE


def _words(name: str, values: tuple[str, ...]) -> type[StrEnum]:
    return StrEnum(name, {value.upper(): value for value in values})  # type: ignore[return-value]


#: The two sorts the module grades: a marked test, and a lab's own result.
ACTIVITY_SORTS = _words("ActivitySort", ("mcq_test", "lab"))
GRADINGS = _words("ActivityGrading", ("auto", "manual"))
ANSWER_MODES = _words("ActivityAssessmentMode", ASSESSMENT_MODES)
SCORES = _words("ActivityScoring", SCORING_POLICIES)
TRACK_ORDERS = _words("TrackOrder", TRACK_GATING_MODES)

# No change history: the module's transfer inserts these rows past the model,
# which a recorded table refuses.
audited(record=False)(QuestionBank)
existing(
    QuestionBank,
    kind(
        "question_bank",
        "Question bank",
        read="learning.course.read",
        change="learning.course.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="id",
        ends=kept("Its versions are retired; the bank stays with its history."),
    ),
)

existing(
    Activity,
    kind(
        "learning_activity",
        "Activity",
        # its own rights: a kind's data is named by its read right
        read="learning.activity.read",
        change="learning.activity.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="title",
        ends="retired_on",
    ),
    # New and Change run the module's own commands (`records.new_activity`).
    forms=True,
    title=text("Title", 200, uses=Use.LIST | Use.SEARCH | Use.CREATE | Use.CHANGE),
    # not changed afterwards: what was handed in was graded as that sort
    type=choice("Sort", ACTIVITY_SORTS, uses=Use.LIST | Use.FILTER | Use.CREATE),
    # listed: it stands before the title in the table, and a list opens with a
    # column it shows
    chapter_number=whole("Lesson number", minimum=1, uses=_WRITTEN | Use.LIST),
    # the pass mark and the weight are decimal fractions in float columns, which
    # no form reads: New asks them, `set_marks` changes them (`records`)
    assessment_mode=choice("Answers shown as", ANSWER_MODES, uses=_WRITTEN),
    grading=choice("Grading", GRADINGS, uses=_WRITTEN),
    max_attempts=whole("Attempts allowed", minimum=1, uses=_WRITTEN),
    scoring_policy=choice("Which score counts", SCORES, uses=_WRITTEN),
    min_attempt_interval_seconds=whole(
        "Seconds between attempts", minimum=0, maximum=2592000, uses=_WRITTEN
    ),
    is_final=flag("Final of the course", False, uses=_WRITTEN),
    retired_on=day("Retired on", uses=Use.LIST | Use.FILTER),
)

existing(
    Track,
    kind(
        "learning_track",
        "Track",
        read="learning.track.read",
        change="learning.track.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends=kept("Ends by being retired; who took it stays."),
    ),
    # New and Change run the module's own checks (`records.new_track`).
    forms=True,
    name=text("Name", 160, uses=Use.LIST | Use.SEARCH | Use.CREATE | Use.CHANGE),
    gating_mode=choice(
        "A course opens after",
        TRACK_ORDERS,
        uses=Use.LIST | Use.FILTER | Use.CREATE | Use.CHANGE,
    ),
)

# No change history: it would show this to anyone who reads the history,
# with or without the right to read the record. It wasn't recorded before.
# The transfer also inserts it past the model.
audited(record=False, private=("person_id", "employee_ref"))(Enrollment)
existing(
    Enrollment,
    kind(
        "learning_enrolment",
        "Enrolment",
        read="learning.class.read",
        change="learning.class.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="id",
        ends=kept("What a learner was enrolled on."),
        made_by=("learning.class.add_member",),
    ),
)

# No change history: the module's transfer inserts these rows past the model,
# which a recorded table refuses.
audited(record=False)(Question)
existing(
    Question,
    kind(
        "learning_question",
        "Question",
        read="learning.course.read",
        change="learning.course.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="id",
        ends=removed_only("from a draft version of its bank"),
    ),
)


#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec("learning.activity.read", "See activities.", ("admin",)),
    PermissionSpec(
        "learning.activity.change",
        "Make, change, retire and bring back activities.",
        ("admin",),
    ),
    PermissionSpec("learning.track.read", "See tracks.", ("admin",)),
    PermissionSpec(
        "learning.track.change", "Make and change tracks and their courses.", ("admin",)
    ),
    PermissionSpec("learning.attempt.read", "See attempt records.", ("admin",)),
    PermissionSpec("learning.attempt.change", "Change attempt records.", ("admin",)),
    PermissionSpec(
        "learning.success_entry.read", "See learner follow-up records.", ("admin",)
    ),
    PermissionSpec(
        "learning.success_entry.change", "Change learner follow-up records.", ("admin",)
    ),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(ActivityAttempt)
existing(
    ActivityAttempt,
    kind(
        "activity_attempt",
        "Attempt",
        read="learning.attempt.read",
        change="learning.attempt.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="started_at",
        ends=kept("A learner's sitting and its result."),
    ),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(SuccessQueueEntry)
existing(
    SuccessQueueEntry,
    kind(
        "learner_follow_up",
        "Learner follow-up",
        read="learning.success_entry.read",
        change="learning.success_entry.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="reason_kind",
        ends=kept("The history of help given to a " "learner."),
    ),
    reason_kind=text("Reason kind", 30),
)
