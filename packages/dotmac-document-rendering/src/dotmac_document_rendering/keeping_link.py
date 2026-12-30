"""Releasing a paper's file by the records module's disposal. Runs exactly when
document rendering, records and files all run.

The paper is declared as a record, its retention triggered by its issue date,
evaluated against legal holds, put in a batch, approved by the person releasing
it and authorised. Only then is the register's own hold on that one file
released and the file's deletion asked. The register's line is never changed:
the record says what was removed, when, by which rule and by whom.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_files import (
    FileError,
    FileState,
    active_link,
    get_file,
    request_deletion,
)
from dotmac_files.holds import list_holds, release_hold
from dotmac_files.references import referencing_tables
from dotmac_files.uses import purge_enabled_uses
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.jobs import JobOutcome, JobSpec
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.settings_models import DomainSettingHistory
from dotmac_records import (
    ApprovalVerdict,
    CutoffRule,
    DeclareRecord,
    DefineRecordSeriesVersion,
    DefineRetentionScheduleVersion,
    FileSnapshot,
    FinalAction,
    PhysicalDeletionConfirmation,
    SourceSnapshot,
    TriggerObservation,
    approve_disposition_batch,
    authorize_destruction,
    confirm_destruction,
    create_disposition_batch,
    declare_record,
    define_record_series_version,
    define_retention_schedule_version,
    disposals,
    evaluate_disposition,
    find_schedule,
    find_series,
    observe_retention_trigger,
    records_of_source,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_document_rendering.files_link import USE
from dotmac_document_rendering.keeping import (
    KEEPING_POINT,
    Disposal,
    Released,
    months_before,
    series_code,
)
from dotmac_document_rendering.models import IssuedDocument
from dotmac_document_rendering.register import hold_reason
from dotmac_document_rendering.screens import _declared

_OWNER: Final = "document_rendering"
_EVENT: Final = "paper.issued"
_SERIES: Final = 1


def _set_by(
    db: Session, tenant_id: UUID, record_type: str
) -> tuple[UUID, datetime] | None:
    """Who set this kind's keeping time now in force, and when."""
    access = _declared().get(record_type)
    if access is None or access.keeping is None:
        return None
    spec = access.keeping.months
    last = db.execute(
        select(
            DomainSettingHistory.changed_by_party_id, DomainSettingHistory.changed_at
        )
        .where(
            DomainSettingHistory.tenant_id == tenant_id,
            DomainSettingHistory.domain == spec.domain,
            DomainSettingHistory.key == spec.key,
        )
        .order_by(DomainSettingHistory.changed_at.desc())
        .limit(1)
    ).first()
    if last is None or last[0] is None:
        return None
    return last[0], _aware(last[1])


def _schedule_and_series(
    db: Session,
    tenant_id: UUID,
    record_type: str,
    *,
    months: int,
    actor_id: UUID,
    now: datetime,
) -> None:
    """One schedule version per number of months: what was once said stays."""
    code = series_code(record_type)
    if find_schedule(db, tenant_id, code, months) is None:
        define_retention_schedule_version(
            db,
            tenant_id=tenant_id,
            command=DefineRetentionScheduleVersion(
                schedule_code=code,
                version=months,
                trigger_event_type=_EVENT,
                # never longer than the months, which the list itself counts
                duration_days=28 * months,
                permanent=False,
                cutoff_rule=CutoffRule.EXACT_DATE,
                final_action=FinalAction.DESTROY,
                disposition_approval_policy="releaser",
                review_cadence_days=365,
                authority=f"keeping time of {months} months set by the administrator",
                accountable_owner="records",
            ),
            actor_id=actor_id,
            recorded_at=now,
        )
    if find_series(db, tenant_id, code, _SERIES) is None:
        define_record_series_version(
            db,
            tenant_id=tenant_id,
            command=DefineRecordSeriesVersion(
                series_code=code,
                version=_SERIES,
                name=f"Issued papers: {record_type}",
                parent_series_code=None,
                responsible_owner="records",
                custodian="files",
                jurisdiction="organisation",
                regulatory_basis="set by the administrator",
                default_schedule_code=code,
                default_schedule_version=months,
                vital_record=False,
                confidentiality="internal",
                transfer_destination="none",
                required_fields=(),
            ),
            actor_id=actor_id,
            recorded_at=now,
        )


class _Records(Disposal):
    code = "records"

    def ready(self, db: Session, tenant_id: UUID) -> bool:
        return USE.code in purge_enabled_uses(db, scope=TenantScope(tenant_id))

    def released(
        self, db: Session, tenant_id: UUID, document_ids: Sequence[UUID]
    ) -> Mapping[UUID, Released]:
        scope = TenantScope(tenant_id)
        return {
            UUID(record.source_id): Released(
                item.authorized_at,
                batch.approved_by,
                record.schedule_version,
                get_file(db, scope=scope, file_id=record.file_id).state
                == FileState.PURGED,
            )
            for record, item, batch in disposals(
                db,
                tenant_id=tenant_id,
                source_owner=_OWNER,
                source_ids=[str(found) for found in document_ids],
            )
        }

    def held(
        self, db: Session, tenant_id: UUID, documents: Sequence[IssuedDocument]
    ) -> Collection[UUID]:
        scope = TenantScope(tenant_id)
        found: set[UUID] = set()
        for row in documents:
            others = [
                hold
                for hold in list_holds(db, scope=scope, file_id=row.file_id)
                if hold.released_at is None and hold.reason != hold_reason(row.id)
            ]
            if (
                others
                or active_link(db, scope=scope, file_id=row.file_id) is not None
                # another module remembers it by its id alone
                or set(referencing_tables(db, tenant_id=tenant_id, file_id=row.file_id))
                - {IssuedDocument.__tablename__}
                # taken over from an old system: the original stays there
                or get_file(db, scope=scope, file_id=row.file_id).taken_over_at
                is not None
            ):
                found.add(row.id)
        return found

    def release(
        self,
        db: Session,
        tenant_id: UUID,
        document: IssuedDocument,
        *,
        months: int,
        about: frozenset[UUID] | None,
        actor_id: UUID,
        now: datetime,
    ) -> None:
        set_by = _set_by(db, tenant_id, document.record_type)
        if set_by is None:  # a time nobody set releases nothing
            raise ValueError("who set this keeping time is not recorded")
        rule_by, rule_at = set_by
        scope = TenantScope(tenant_id)
        _schedule_and_series(
            db,
            tenant_id,
            document.record_type,
            months=months,
            actor_id=rule_by,
            now=rule_at,
        )
        code = series_code(document.record_type)
        record = records_of_source(
            db,
            tenant_id=tenant_id,
            source_owner=_OWNER,
            source_ids=[str(document.id)],
        ).get(str(document.id)) or declare_record(
            db,
            tenant_id=tenant_id,
            command=DeclareRecord(
                source=SourceSnapshot(
                    owner=_OWNER,
                    source_type=document.record_type,
                    source_id=str(document.id),
                    source_version="1",
                    authority="issued document register",
                ),
                file=FileSnapshot(
                    document.file_id,
                    document.fingerprint,
                    "application/pdf",
                    document.size_bytes,
                ),
                series_code=code,
                series_version=_SERIES,
                schedule_code=code,
                schedule_version=months,
                metadata={
                    "number": document.number,
                    "rule_set_by": str(rule_by),
                    "rule_set_at": rule_at.isoformat(),
                    # the schedule counts 28 days a month; this is the day that
                    # counted
                    "counted_due_day": str(
                        _due_day(_aware(document.issued_at), months)
                    ),
                    **(
                        {}
                        if about is None
                        else {"about": sorted(str(one) for one in about)}
                    ),
                },
                sensitivity="internal",
                access_restrictions=(),
                declared_by=actor_id,
                declared_at=now,
            ),
        )
        observe_retention_trigger(
            db,
            tenant_id=tenant_id,
            record_id=record.id,
            observation=TriggerObservation(
                source_owner=_OWNER,
                source_event_id=f"issued:{document.id}",
                source_fingerprint=document.fingerprint.removeprefix("sha256:"),
                event_type=_EVENT,
                source_version="1",
                occurred_at=_aware(document.issued_at),
                observed_at=now,
                provenance={},
            ),
        )
        said: dict[str, Any] = {
            "evaluated_at": now,
            "source_state_fingerprint": document.fingerprint,
            # the module's own answer was asked before this
            "source_allows_disposition": True,
        }
        evaluation = evaluate_disposition(
            db, tenant_id=tenant_id, record_id=record.id, **said
        )
        batch = create_disposition_batch(
            db,
            tenant_id=tenant_id,
            evaluations=(evaluation,),
            actor_id=actor_id,
            recorded_at=now,
        )
        approve_disposition_batch(
            db,
            tenant_id=tenant_id,
            batch_id=batch.id,
            verdict=ApprovalVerdict(uuid4(), batch.content_digest, True, now),
            actor_id=actor_id,
            recorded_at=now,
        )
        authorize_destruction(
            db, tenant_id=tenant_id, batch_id=batch.id, record_id=record.id, **said
        )
        # the register's hold on this one file ends; any other one refuses below
        for hold in list_holds(db, scope=scope, file_id=document.file_id):
            if hold.released_at is None and hold.reason == hold_reason(document.id):
                release_hold(
                    db,
                    scope=scope,
                    hold_id=hold.hold_id,
                    released_by=actor_id,
                    now=now,
                )
        try:
            request_deletion(db, scope=scope, file_id=document.file_id, now=now)
        except FileError as error:  # something still holds or uses the file
            raise ValueError(str(error)) from error


def _due_day(issued: datetime, months: int) -> date:
    """The last day of the whole months from the day of issue."""
    return months_before(issued, -months).date()


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def confirm_removed_job(
    session: Session, scope: TenantScope, run_context: Any
) -> JobOutcome:
    """Note on the record that Files has purged what a person released. It
    removes nothing itself."""
    now = datetime.now(UTC)
    noted = 0
    for record, item, _batch in disposals(
        session,
        tenant_id=scope.tenant_id,
        source_owner=_OWNER,
        waiting=True,
    ):
        stored = get_file(session, scope=scope, file_id=record.file_id)
        if stored.state != FileState.PURGED:
            continue
        confirm_destruction(
            session,
            tenant_id=scope.tenant_id,
            confirmation=PhysicalDeletionConfirmation(
                authorization_id=item.authorization_id,
                file_id=record.file_id,
                checksum_sha256=record.checksum_sha256,
                physical_state="purged",
                confirmed_at=now,
                provider_evidence_ref=f"files:{record.file_id}",
            ),
            actor_id=None,  # noted by this job; who released it is on the batch
        )
        noted += 1
    return JobOutcome(detail=f"noted {noted}", counters={"noted": noted})


module = ModuleManifest(
    code="document_rendering_keeping",
    version="0.1.0",
    joins=("document_rendering", "records", "files"),
    effects=("none",),
    job_package="dotmac_document_rendering",
    contributions=(Contribution(KEEPING_POINT, _Records()),),
    jobs=(
        JobSpec(
            code="confirm_removed_papers",
            handler=("dotmac_document_rendering.keeping_link:confirm_removed_job"),
            plane=ModulePlane.TENANT,
            interval_seconds=3600,
            description="Note which released papers have had their file purged.",
        ),
    ),
)

__all__ = ["module"]
