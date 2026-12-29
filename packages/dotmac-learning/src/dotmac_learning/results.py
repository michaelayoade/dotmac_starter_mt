"""Caller-transaction result composition and writes; no product side effects."""

from __future__ import annotations

import json
from copy import deepcopy
from uuid import UUID

from dotmac_kernel.models import Party, PartyPerson, PartyType
from pydantic import JsonValue, TypeAdapter
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, SessionTransaction

from . import completion, events
from .event_contracts import EventEmission, EventFact, EventWrite
from .models import (
    Activity,
    Certificate,
    CourseCompletion,
    LearningEvent,
    Score,
    Submission,
)
from .progress_contracts import (
    CertificateFact,
    CertificateIssue,
    CompletionCommand,
    CompletionFact,
    CompletionResult,
    ScoreFact,
)
from .result_contracts import (
    AdmissionContention,
    AdmissionDecision,
    AdmissionObservation,
    AdmissionRefused,
    AttemptAdmissionPolicy,
    GradedResult,
    LabResultCommand,
    LabResultRead,
    MCQResultCommand,
    OverrideScoreCommand,
    ResultBadRequest,
    ResultWrite,
    SubmissionFact,
    SubmitMCQCommand,
    TransactionChanged,
)

_JSON: TypeAdapter[JsonValue] = TypeAdapter(JsonValue)
_ANSWERS = TypeAdapter(dict[str, JsonValue])


def _transaction(db: Session) -> tuple[SessionTransaction, SessionTransaction | None]:
    root = db.get_transaction()
    if root is None or not root.is_active:
        raise TransactionChanged(
            "An already active caller root transaction is required."
        )
    nested = db.get_nested_transaction()
    if nested is not None and not nested.is_active:
        raise TransactionChanged("The caller savepoint is not active.")
    return root, nested


def _unchanged(
    db: Session, boundary: tuple[SessionTransaction, SessionTransaction | None]
) -> None:
    if _transaction(db) != boundary:
        raise TransactionChanged("Policy changed the caller transaction boundary.")


def _activity(db: Session, tenant_id: UUID, activity_id: UUID) -> Activity:
    activity = db.scalar(
        select(Activity)
        .where(Activity.tenant_id == tenant_id, Activity.id == activity_id)
        .execution_options(populate_existing=True)
    )
    if activity is None:
        raise ResultBadRequest("activity not found for tenant")
    return activity


def _refuse_newcomer(
    db: Session, tenant_id: UUID, activity_id: UUID, person_id: UUID
) -> None:
    """A retired activity takes nobody new; who has started it may finish."""
    retired = select(Activity.retired_on).where(
        Activity.tenant_id == tenant_id, Activity.id == activity_id
    )
    if db.scalar(retired) is None:
        return
    from .attempt_models import ActivityAttempt

    for model in (Submission, ActivityAttempt):
        started = select(model.id).where(
            model.tenant_id == tenant_id,
            model.activity_id == activity_id,
            model.person_id == person_id,
        )
        if db.scalar(started.limit(1)) is not None:
            return
    raise AdmissionRefused("This activity is retired and takes nobody new.")


def _lock_learner(db: Session, tenant_id: UUID, person_id: UUID) -> None:
    person = db.scalar(
        select(Party)
        .where(Party.tenant_id == tenant_id, Party.id == person_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    if person is None or person.party_type != PartyType.person:
        raise AdmissionRefused("Learner account no longer exists.")
    try:
        profile = db.scalar(
            select(PartyPerson.party_id)
            .where(PartyPerson.party_id == person_id)
            .with_for_update(read=True, key_share=True, nowait=True)
        )
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) == "55P03":
            raise AdmissionContention(
                "Learner profile is contended; caller rollback required."
            ) from exc
        raise
    if profile is None:
        raise AdmissionRefused("Learner account no longer exists.")


def _observation(
    db: Session, payload: MCQResultCommand | SubmitMCQCommand
) -> AdmissionObservation:
    activity = _activity(db, payload.tenant_id, payload.activity_id)
    used = int(
        db.scalar(
            select(func.count())
            .select_from(Submission)
            .where(
                Submission.tenant_id == payload.tenant_id,
                Submission.person_id == payload.person_id,
                Submission.activity_id == payload.activity_id,
            )
        )
        or 0
    )
    last_attempt_at = db.scalar(
        select(func.max(Submission.created_at)).where(
            Submission.tenant_id == payload.tenant_id,
            Submission.person_id == payload.person_id,
            Submission.activity_id == payload.activity_id,
        )
    )
    return AdmissionObservation(
        tenant_id=payload.tenant_id,
        person_id=payload.person_id,
        activity_id=activity.id,
        course_id=activity.course_id,
        max_attempts=activity.max_attempts,
        used=used,
        activity_type=activity.type,
        grading=activity.grading,
        pass_threshold=activity.pass_threshold,
        assessment_mode=activity.assessment_mode,
        bank_id=activity.bank_id,
        question_count=activity.question_count,
        min_attempt_interval_seconds=activity.min_attempt_interval_seconds,
        last_attempt_at=last_attempt_at,
        bank_version_id=activity.bank_version_id,
    )


def _score_fact(score: Score) -> ScoreFact:
    return ScoreFact(
        **{
            name: deepcopy(getattr(score, name))
            for name in (
                "id",
                "tenant_id",
                "submission_id",
                "score",
                "max_score",
                "fraction",
                "passed",
                "source",
                "override_reason",
                "created_at",
                "updated_at",
            )
        },
        per_item=_JSON.validate_python(deepcopy(score.per_item)),
    )


def _submission_fact(sub: Submission) -> SubmissionFact:
    return SubmissionFact(
        answers=_ANSWERS.validate_python(deepcopy(sub.answers)),
        **{
            name: deepcopy(getattr(sub, name))
            for name in (
                "id",
                "tenant_id",
                "activity_id",
                "person_id",
                "attempt_no",
                "created_at",
                "updated_at",
            )
        },
    )


def _append_submission(
    db: Session,
    payload: MCQResultCommand | SubmitMCQCommand | LabResultCommand,
    activity_id: UUID,
    course_id: UUID,
    *,
    lab: bool = False,
) -> tuple[Submission, list[EventEmission]]:
    previous = db.scalar(
        select(func.coalesce(func.max(Submission.attempt_no), 0)).where(
            Submission.tenant_id == payload.tenant_id,
            Submission.activity_id == payload.activity_id,
            Submission.person_id == payload.person_id,
        )
    )
    answers = (
        {"seed": payload.seed, "instance": str(payload.instance_id)}
        if isinstance(payload, LabResultCommand)
        else deepcopy(payload.answers)
    )
    sub = Submission(
        tenant_id=payload.tenant_id,
        person_id=payload.person_id,
        activity_id=payload.activity_id,
        answers=answers,
        attempt_no=int(previous or 0) + 1,
    )
    db.add(sub)
    db.flush()
    detail: dict[str, JsonValue] = {
        "activity_id": str(activity_id),
        "attempt_no": sub.attempt_no,
    }
    if lab:
        detail["lab"] = True
    emitted = [
        events.emit(
            db,
            EventWrite(
                tenant_id=payload.tenant_id,
                person_id=payload.person_id,
                kind="submission_made",
                course_id=course_id,
                subject_id=sub.id,
                detail=detail,
            ),
        )
    ]
    return sub, emitted


def _append_score(
    db: Session,
    payload: MCQResultCommand | SubmitMCQCommand | LabResultCommand,
    sub: Submission,
    grade: GradedResult,
    activity_id: UUID,
    course_id: UUID,
    emitted: list[EventEmission],
    *,
    lab: bool = False,
) -> ResultWrite:
    values = grade.model_dump()
    values.update(source="auto", override_reason=None)
    score = Score(tenant_id=payload.tenant_id, submission_id=sub.id, **values)
    db.add(score)
    db.flush()
    detail: dict[str, JsonValue] = {
        "activity_id": str(activity_id),
        "passed": score.passed,
        "fraction": score.fraction,
    }
    if lab:
        detail["lab"] = True
    emitted.append(
        events.emit(
            db,
            EventWrite(
                tenant_id=payload.tenant_id,
                person_id=payload.person_id,
                kind="work_graded",
                course_id=course_id,
                subject_id=sub.id,
                detail=detail,
            ),
        )
    )
    if isinstance(payload, LabResultCommand):
        emitted.append(
            events.emit(
                db,
                EventWrite(
                    tenant_id=payload.tenant_id,
                    person_id=payload.person_id,
                    kind="lab_check_passed" if score.passed else "lab_check_failed",
                    course_id=course_id,
                    subject_id=activity_id,
                    detail={
                        "instance": str(payload.instance_id),
                        "checks": len(grade.per_item),
                    },
                ),
            )
        )
    consequence = completion.recompute_completion(
        db,
        CompletionCommand(
            tenant_id=payload.tenant_id,
            person_id=payload.person_id,
            course_id=course_id,
        ),
    )
    return ResultWrite(
        _submission_fact(sub), _score_fact(score), consequence, tuple(emitted)
    )


def _append(
    db: Session,
    payload: MCQResultCommand | LabResultCommand,
    activity: Activity,
    *,
    lab: bool = False,
) -> ResultWrite:
    sub, emitted = _append_submission(
        db, payload, activity.id, activity.course_id, lab=lab
    )
    grade = payload.grading
    if not lab and activity.grading == "manual":
        return ResultWrite(_submission_fact(sub), None, None, tuple(emitted))
    if grade is None:
        raise ResultBadRequest("An externally validated grade is required.")
    return _append_score(
        db, payload, sub, grade, activity.id, activity.course_id, emitted, lab=lab
    )


def record_mcq_result(
    db: Session, payload: MCQResultCommand, *, policy: AttemptAdmissionPolicy
) -> ResultWrite:
    """Serialize admission, invoke the trusted policy, then allocate MAX+1.

    The policy receives no Session/ORM/SQL capability. Its trusted product
    reader must be bound to this exact caller Session and observation IDs.
    Boundary checks detect misuse; they cannot undo a callback's commit.
    Existing activity/grant edits are not serialized by this learner lock.
    """
    boundary = _transaction(db)
    payload = payload.model_copy(deep=True)
    _admit_mcq(db, payload, policy, boundary)
    return _append(db, payload, _activity(db, payload.tenant_id, payload.activity_id))


def _admit_mcq(
    db: Session,
    payload: MCQResultCommand | SubmitMCQCommand,
    policy: AttemptAdmissionPolicy,
    boundary: tuple[SessionTransaction, SessionTransaction | None],
) -> AdmissionObservation:
    if db.connection().get_isolation_level().upper() != "READ COMMITTED":
        raise TransactionChanged("Admission requires READ COMMITTED isolation.")
    _lock_learner(db, payload.tenant_id, payload.person_id)
    _refuse_newcomer(db, payload.tenant_id, payload.activity_id, payload.person_id)
    observation = _observation(db, payload)
    if observation.activity_type != "mcq_test":
        raise ResultBadRequest(
            f"{observation.activity_type!r} activities are not graded here; "
            "use the lab workspace to submit this activity."
        )
    if (
        isinstance(payload, MCQResultCommand)
        and observation.grading != "manual"
        and payload.grading is None
    ):
        raise ResultBadRequest("An externally validated grade is required.")
    _unchanged(db, boundary)
    try:
        decision = policy.evaluate(observation)
    finally:
        _unchanged(db, boundary)
    _lock_learner(db, payload.tenant_id, payload.person_id)
    if _observation(db, payload) != observation:
        raise AdmissionRefused(
            "Admission observations changed during policy evaluation."
        )
    if not isinstance(decision, AdmissionDecision):
        raise TypeError("Policy must return AdmissionDecision.")
    if not decision.allowed:
        raise AdmissionRefused("No attempts remaining.")
    return observation


def submit_mcq_activity(db: Session, payload: SubmitMCQCommand) -> ResultWrite:
    """Admit, read questions, append submission/event, then grade and score.

    Required failures propagate in the caller's transaction. In particular a
    Python grading error leaves its submission/event staged for caller rollback.
    Activity/grant authoring is not serialized by the learner admission lock;
    the admitted immutable terms govern this operation, not a later refresh.
    """
    from .assessment_reads import questions_for
    from .attempt_policy import BoundAttemptPolicy
    from .grading import grade_submission

    boundary = _transaction(db)
    payload = payload.model_copy(deep=True)
    activity = _activity(db, payload.tenant_id, payload.activity_id)
    if activity.type != "mcq_test":
        raise ResultBadRequest(
            f"{activity.type!r} activities are not graded here; "
            "use the lab workspace to submit this activity."
        )
    observation = _admit_mcq(
        db,
        payload,
        BoundAttemptPolicy(
            db, payload.tenant_id, payload.person_id, payload.activity_id
        ),
        boundary,
    )
    # Grade against the sitting's pinned bank version when one exists:
    # the open attempt's pin wins, then the activity's serving version,
    # then the historical bank-level read for unpinned estate.
    from .attempt_models import ActivityAttempt

    open_attempt = db.scalars(
        select(ActivityAttempt)
        .where(ActivityAttempt.tenant_id == observation.tenant_id)
        .where(ActivityAttempt.activity_id == observation.activity_id)
        .where(ActivityAttempt.person_id == payload.person_id)
        .where(ActivityAttempt.submitted_at.is_(None))
        .order_by(ActivityAttempt.started_at.desc())
    ).first()
    pin = open_attempt.bank_version_id if open_attempt is not None else None
    if pin is None:
        pin = observation.bank_version_id
    questions = (
        questions_for(
            db,
            tenant_id=observation.tenant_id,
            bank_id=observation.bank_id,
            only_ext_ids=payload.only_ext_ids,
            bank_version_id=pin,
        )
        if observation.bank_id is not None or pin is not None
        else []
    )
    sub, emitted = _append_submission(
        db, payload, observation.activity_id, observation.course_id
    )
    if observation.grading == "manual":
        return ResultWrite(_submission_fact(sub), None, None, tuple(emitted))
    grade = grade_submission(
        payload.answers,
        questions,
        observation.pass_threshold,
        missing_question_weight=payload.missing_question_weight,
    )
    return _append_score(
        db, payload, sub, grade, observation.activity_id, observation.course_id, emitted
    )


_LAB_CALL = text(
    "SELECT submission_id, attempt_no, score_id, completion_id, "
    "first_completion, certificate_id, certificate_created, course_id, "
    "prior_pass_exists, event_kinds, event_statuses, event_ids "
    "FROM mod_learning.record_lab_result_v1("
    "CAST(:tenant_id AS pg_catalog.uuid), CAST(:person_id AS pg_catalog.uuid), "
    "CAST(:activity_id AS pg_catalog.uuid), "
    "CAST(:instance_id AS pg_catalog.uuid), "
    "CAST(:seed AS pg_catalog.jsonb), :score, :max_score, :fraction, :passed, "
    "CAST(:per_item AS pg_catalog.jsonb))"
)


def _expire_lab_touched(
    db: Session, payload: LabResultCommand, course_id: UUID
) -> None:
    """Expire identity-map rows the SQL writer may have changed (D4)."""
    submission_ids: set[UUID] = set()
    for obj in list(db.identity_map.values()):
        if (
            isinstance(obj, Submission)
            and obj.tenant_id == payload.tenant_id
            and obj.person_id == payload.person_id
            and obj.activity_id == payload.activity_id
        ):
            submission_ids.add(obj.id)
            db.expire(obj)
    for obj in list(db.identity_map.values()):
        if (
            isinstance(obj, CourseCompletion | Certificate)
            and obj.tenant_id == payload.tenant_id
            and obj.person_id == payload.person_id
            and obj.course_id == course_id
        ):
            db.expire(obj)
        elif (
            isinstance(obj, Score)
            and obj.tenant_id == payload.tenant_id
            and obj.submission_id in submission_ids
        ):
            db.expire(obj)


def _emission(db: Session, status: str, event_id: UUID | None) -> EventEmission:
    if status == "recorded":
        if event_id is None:
            raise RuntimeError("recorded learning event has no event id")
        event = db.get(LearningEvent, event_id)
        if event is None:
            raise RuntimeError("recorded learning event is unavailable")
        return EventEmission(
            "recorded",
            EventFact(
                id=event.id,
                tenant_id=event.tenant_id,
                person_id=event.person_id,
                kind=event.kind,
                course_id=event.course_id,
                subject_id=event.subject_id,
                detail=deepcopy(_JSON.validate_python(event.detail)),
                occurred_at=event.occurred_at,
                created_at=event.created_at,
                updated_at=event.updated_at,
            ),
        )
    if status == "suppressed":
        return EventEmission("suppressed")
    return EventEmission("failed")


def record_lab_result(db: Session, payload: LabResultCommand) -> ResultWrite:
    """Append a product-authorized live lab result without learner admission locks.

    The lr_0011 SQL capability is the single lab ledger writer; this
    delegates to it on the caller's Session (flush first, then targeted
    expire) and rebuilds the same ``ResultWrite`` the Python writer
    returned. The caller's role needs EXECUTE on the capability, which
    product composition grants; Learning grants it to nobody.

    A capability refusal (SQLSTATE 22004/22023) is mapped to
    ``ResultBadRequest``, but the underlying database error has already
    aborted the caller's transaction: the caller MUST roll back its
    root transaction (or its savepoint, where it opened one around
    this call) before issuing any further SQL. Catching
    ``ResultBadRequest`` and continuing in the same transaction will
    only surface PostgreSQL's aborted-transaction error.
    """
    _transaction(db)
    activity = _activity(db, payload.tenant_id, payload.activity_id)
    if activity.type != "lab":
        raise ResultBadRequest("Lab results require a lab activity.")
    _refuse_newcomer(db, payload.tenant_id, activity.id, payload.person_id)
    grade = payload.grading
    db.flush()
    try:
        row = (
            db.execute(
                _LAB_CALL,
                {
                    "tenant_id": payload.tenant_id,
                    "person_id": payload.person_id,
                    "activity_id": payload.activity_id,
                    "instance_id": payload.instance_id,
                    "seed": json.dumps(payload.seed),
                    "score": grade.score,
                    "max_score": grade.max_score,
                    "fraction": grade.fraction,
                    "passed": grade.passed,
                    "per_item": json.dumps(grade.per_item),
                },
            )
            .mappings()
            .one()
        )
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) in ("22004", "22023"):
            raise ResultBadRequest(
                "lab result refused by the learning ledger capability"
            ) from exc
        raise
    course_id = row["course_id"]
    _expire_lab_touched(db, payload, course_id)
    sub = db.get(Submission, row["submission_id"])
    score = db.get(Score, row["score_id"])
    comp = db.get(CourseCompletion, row["completion_id"])
    if sub is None or score is None or comp is None:
        raise RuntimeError("lab result rows are unavailable after delegation")
    emissions: list[tuple[str, EventEmission]] = [
        (kind, _emission(db, status, event_id))
        for kind, status, event_id in zip(
            row["event_kinds"], row["event_statuses"], row["event_ids"], strict=True
        )
    ]
    certificate = None
    if row["certificate_id"] is not None:
        cert = db.get(Certificate, row["certificate_id"])
        if cert is None:
            raise RuntimeError("certificate row is unavailable after delegation")
        cert_event = next(
            (em for kind, em in emissions if kind == "certificate_earned"), None
        )
        if row["certificate_created"] and cert_event is None:
            raise RuntimeError("created certificate has no certificate_earned emission")
        certificate = CertificateIssue(
            certificate=CertificateFact(
                id=cert.id,
                tenant_id=cert.tenant_id,
                person_id=cert.person_id,
                course_id=cert.course_id,
                serial=cert.serial,
                issued_at=cert.issued_at,
                created_at=cert.created_at,
                updated_at=cert.updated_at,
                expires_at=cert.expires_at,
            ),
            created=bool(row["certificate_created"]),
            event=cert_event if row["certificate_created"] else None,
        )
    consequence = CompletionResult(
        completion=CompletionFact(
            id=comp.id,
            tenant_id=comp.tenant_id,
            person_id=comp.person_id,
            course_id=comp.course_id,
            status=comp.status,
            pct=comp.pct,
            completed_at=comp.completed_at,
            created_at=comp.created_at,
            updated_at=comp.updated_at,
        ),
        first_completion=bool(row["first_completion"]),
        certificate=certificate,
    )
    return ResultWrite(
        _submission_fact(sub),
        _score_fact(score),
        consequence,
        tuple(em for kind, em in emissions if kind != "certificate_earned"),
    )


def override_score(db: Session, payload: OverrideScoreCommand) -> ResultWrite:
    """Append another score; retain source override arithmetic and multiplicity."""
    _transaction(db)
    sub = db.scalar(
        select(Submission).where(
            Submission.tenant_id == payload.tenant_id,
            Submission.id == payload.submission_id,
        )
    )
    if sub is None:
        raise ResultBadRequest("submission not found for tenant")
    activity = _activity(db, payload.tenant_id, sub.activity_id)
    fraction = payload.score_value / payload.max_score if payload.max_score else 0.0
    score = Score(
        tenant_id=payload.tenant_id,
        submission_id=sub.id,
        score=payload.score_value,
        max_score=payload.max_score,
        fraction=fraction,
        passed=payload.max_score > 0 and fraction >= activity.pass_threshold,
        per_item=[],
        source="override",
        override_reason=payload.reason,
    )
    db.add(score)
    db.flush()
    consequence = completion.recompute_completion(
        db,
        CompletionCommand(
            tenant_id=payload.tenant_id,
            person_id=sub.person_id,
            course_id=activity.course_id,
        ),
    )
    return ResultWrite(_submission_fact(sub), _score_fact(score), consequence, ())


def read_lab_result(db: Session, query: LabResultRead) -> ScoreFact | None:
    """Read the latest linked score in the supplied instance/check window.

    This reads the caller's transaction, including already-flushed changes;
    it does not prove durability beyond that transaction. Core projections avoid
    cached ORM provenance and preserve caller pending values/history. This
    explicitly read-only lookup suppresses autoflush, without owning a boundary.
    Academy retains operation eligibility, authorization and reset/deploy policy.
    """
    if (
        query.claimed_at is None
        or query.finished_at is None
        or query.claimed_at > query.finished_at
    ):
        return None
    scores, submissions = Score.__table__, Submission.__table__
    statement = (
        select(*scores.c)
        .join(
            submissions,
            (scores.c.submission_id == submissions.c.id)
            & (scores.c.tenant_id == submissions.c.tenant_id),
        )
        .where(
            scores.c.tenant_id == query.tenant_id,
            submissions.c.tenant_id == query.tenant_id,
            submissions.c.person_id == query.person_id,
            submissions.c.activity_id == query.activity_id,
            submissions.c.answers["instance"].astext == str(query.instance_id),
            submissions.c.created_at >= query.claimed_at,
            submissions.c.created_at <= query.finished_at,
        )
        .order_by(scores.c.created_at.desc(), scores.c.id.desc())
        .limit(1)
    )
    with db.no_autoflush:
        row = db.execute(statement).mappings().first()
    if row is None:
        return None
    return ScoreFact(
        **{
            name: deepcopy(row[name])
            for name in (
                "id",
                "tenant_id",
                "submission_id",
                "score",
                "max_score",
                "fraction",
                "passed",
                "source",
                "override_reason",
                "created_at",
                "updated_at",
            )
        },
        per_item=_JSON.validate_python(deepcopy(row["per_item"])),
    )
