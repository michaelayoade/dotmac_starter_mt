"""Real-Postgres canaries for campaign isolation and failure races.

The reference assembly builds but does not compose campaigns. This file creates
a disposable database, composes only the kernel and campaigns lineages, and
drives the online role. SQLite is intentionally not accepted as RLS,
concurrency, or outbox-loss evidence.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from threading import Barrier

import pytest
from dotmac_campaigns import (
    AudienceBatch,
    AudienceCandidate,
    CampaignKind,
    CampaignNotFound,
    CampaignStatus,
    CreateCampaign,
    DeliveryState,
    EnrollmentResult,
    InvalidTransition,
    RecipientStopReason,
    SequenceBlocked,
    SequenceStep,
    StopRecipient,
    accept_due_work,
    accept_enrollment_deadline,
    authorize_delivery,
    campaign_snapshot,
    create_campaign,
    enroll_campaign_recipient,
    ingest_audience,
    repair_missing_publications,
    report_drift,
    schedule_campaign,
    stop_recipient,
)
from dotmac_campaigns.contracts import DueWorkTrigger, TimerIdentity
from dotmac_campaigns.fakes import FakeRenderer, FakeSenderResolver, FakeTimerPort
from dotmac_campaigns.manifest import module
from dotmac_campaigns.models import (
    ALL_MODELS,
    CampaignAudience,
    CampaignDeliveryIntent,
    CampaignRecipient,
    CampaignRecipientStep,
    CampaignRecipientStop,
)
from dotmac_kernel.consent import register_marketing_categories, suppress
from dotmac_kernel.migrations.catalog import audit_live_schemas
from dotmac_kernel.namespaces import NamespaceRegistry
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

REPO_ROOT = Path(__file__).resolve().parent.parent
KERNEL_VERSIONS = (
    REPO_ROOT / "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions"
)
CAMPAIGNS_VERSIONS = (
    REPO_ROOT / "packages/dotmac-campaigns/src/dotmac_campaigns/migrations/versions"
)
NOW = datetime(2026, 8, 18, 8, 0, tzinfo=UTC)


def _superuser_url() -> str:
    url = os.getenv("TEST_MIGRATION_DATABASE_URL") or os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set — campaigns RLS needs Postgres")
    return url


def _url_for(base_url: str, dbname: str, *, user: str | None = None) -> str:
    scheme_userhost, _, _ = base_url.rpartition("/")
    if user is not None:
        scheme, _, userhost = scheme_userhost.partition("://")
        host = userhost.rpartition("@")[2]
        scheme_userhost = f"{scheme}://{user}@{host}"
    return f"{scheme_userhost}/{dbname}"


@pytest.fixture
def migrated_scratch(request: pytest.FixtureRequest) -> Iterator[tuple[str, str]]:
    superuser = _superuser_url()
    name = f"campaigns_rls_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    setup = create_engine(_url_for(superuser, name), isolation_level="AUTOCOMMIT")
    with setup.connect() as conn:
        conn.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
        conn.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
        conn.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO app_user'))
        conn.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
    setup.dispose()
    admin_url = _url_for(superuser, name, user="app_admin")
    try:
        from alembic import command
        from alembic.config import Config

        cfg = Config(str(REPO_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        cfg.set_main_option(
            "version_locations", f"{KERNEL_VERSIONS} {CAMPAIGNS_VERSIONS}"
        )
        os.environ["MIGRATION_DATABASE_URL"] = admin_url
        command.upgrade(cfg, getattr(request, "param", "heads"))
        yield admin_url, _url_for(superuser, name, user="app_user")
    finally:
        with server.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :name AND pid <> pg_backend_pid()"
                ),
                {"name": name},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        server.dispose()


def _seed_tenants(admin_url: str) -> tuple[uuid.UUID, uuid.UUID]:
    tenant_a, tenant_b = uuid.uuid4(), uuid.uuid4()
    engine = create_engine(admin_url)
    with engine.begin() as conn:
        for tenant_id, slug in ((tenant_a, "alpha"), (tenant_b, "bravo")):
            conn.execute(
                text(
                    "INSERT INTO public.tenants (id, slug, name) "
                    "VALUES (:id, :slug, :name)"
                ),
                {"id": tenant_id, "slug": slug, "name": slug.title()},
            )
    engine.dispose()
    return tenant_a, tenant_b


def _command(code: str = "onboarding") -> CreateCampaign:
    return CreateCampaign(
        code=code,
        name="Onboarding",
        kind=CampaignKind.NURTURE,
        channel="email",
        timezone="Africa/Lagos",
        scheduled_at=NOW,
        send_window_start=time(8),
        send_window_end=time(18),
        sender_key="growth",
        steps=(
            SequenceStep(
                position=0,
                delay=timedelta(0),
                template_slug="welcome",
                template_channel="email",
            ),
            SequenceStep(
                position=1,
                delay=timedelta(days=1),
                template_slug="follow-up",
                template_channel="email",
                advance_on=frozenset({DeliveryState.DELIVERED}),
            ),
        ),
        evidence_expires_at=NOW + timedelta(days=365),
        pii_expires_at=NOW + timedelta(days=30),
    )


def _audience() -> AudienceBatch:
    return AudienceBatch(
        source_owner="test.cohort",
        source_version="v1",
        source_fingerprint="a" * 64,
        eligibility_reason="fixture",
        candidates=(
            AudienceCandidate(
                source_subject_id="person-1",
                channel="email",
                address="person@example.com",
                context={"first_name": "Ada"},
                eligibility_reason="fixture",
            ),
        ),
    )


def _tenant_session(app_url: str, tenant_id: uuid.UUID) -> Session:
    session = Session(create_engine(app_url))
    session.execute(
        text("SELECT set_config('app.current_tenant', :tenant, false)"),
        {"tenant": str(tenant_id)},
    )
    register_marketing_categories("campaign")
    return session


def _seed_campaign(db: Session, tenant_id: uuid.UUID):
    campaign = create_campaign(
        db,
        tenant_id=tenant_id,
        command=_command(),
        idempotency_key="create",
        idempotency_expires_at=NOW + timedelta(days=7),
        recorded_at=NOW,
    )
    ingest_audience(
        db,
        tenant_id=tenant_id,
        campaign_id=campaign.id,
        batch=_audience(),
        idempotency_key="audience",
        idempotency_expires_at=NOW + timedelta(days=7),
        evaluated_at=NOW,
    )
    return campaign


def test_dated_deadline_is_tenant_scoped_and_immutable_after_scheduling(
    migrated_scratch: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_scratch
    tenant, other = _seed_tenants(admin_url)
    deadline = NOW + timedelta(hours=15)
    timers = FakeTimerPort()
    with _tenant_session(app_url, tenant) as db:
        campaign = create_campaign(
            db,
            tenant_id=tenant,
            command=replace(_command(), delivery_expires_at=deadline),
            idempotency_key="dated-create",
            idempotency_expires_at=NOW + timedelta(days=7),
            recorded_at=NOW,
        )
        ingest_audience(
            db,
            tenant_id=tenant,
            campaign_id=campaign.id,
            batch=_audience(),
            idempotency_key="dated-audience",
            idempotency_expires_at=NOW + timedelta(days=7),
            evaluated_at=NOW,
        )
        schedule_campaign(
            db,
            tenant_id=tenant,
            campaign_id=campaign.id,
            timers=timers,
            idempotency_key="dated-schedule",
            idempotency_expires_at=NOW + timedelta(days=7),
            recorded_at=NOW,
        )
        accepted = accept_due_work(
            db,
            tenant_id=tenant,
            trigger=timers.only_current_trigger(),
            timers=timers,
            renderer=FakeRenderer(),
            senders=FakeSenderResolver(),
            idempotency_key="dated-due",
            idempotency_expires_at=NOW + timedelta(days=7),
            accepted_at=NOW,
        )
        campaign_id, dispatch_id = campaign.id, accepted.dispatch_id
        assert dispatch_id is not None
        assert (
            campaign_snapshot(
                db, tenant_id=tenant, campaign_id=campaign_id
            ).delivery_expires_at
            == deadline
        )
        db.commit()
    with _tenant_session(app_url, other) as db:
        with pytest.raises(CampaignNotFound):
            campaign_snapshot(db, tenant_id=other, campaign_id=campaign_id)
    with _tenant_session(app_url, tenant) as db:
        with pytest.raises(DBAPIError, match="campaign snapshot is immutable"):
            db.execute(
                text(
                    "UPDATE mod_campaigns.campaign_revisions "
                    "SET delivery_expires_at=:later WHERE campaign_id=:id"
                ),
                {"later": deadline + timedelta(days=1), "id": campaign_id},
            )
        db.rollback()
    with _tenant_session(app_url, tenant) as db:
        denied = authorize_delivery(
            db, tenant_id=tenant, dispatch_id=dispatch_id, evaluated_at=deadline
        )
        assert not denied.allowed and denied.reason == "campaign_delivery_expired"
        db.commit()


@pytest.mark.parametrize("migrated_scratch", ["ca_0001_campaigns"], indirect=True)
def test_deadline_upgrade_preserves_existing_unbounded_revisions(
    migrated_scratch: tuple[str, str],
) -> None:
    from alembic import command
    from alembic.config import Config

    admin_url, app_url = migrated_scratch
    tenant, _ = _seed_tenants(admin_url)
    campaign_id, revision_id = uuid.uuid4(), uuid.uuid4()
    engine = create_engine(admin_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO mod_campaigns.campaigns "
                    "(id,tenant_id,code,name,status,scheduled_at,"
                    "evidence_expires_at,pii_expires_at) "
                    "VALUES (:id,:tenant,'legacy','Legacy','draft',"
                    ":now,:retention,:retention)"
                ),
                {
                    "id": campaign_id,
                    "tenant": tenant,
                    "now": NOW,
                    "retention": NOW + timedelta(days=30),
                },
            )
            conn.execute(
                text(
                    "INSERT INTO mod_campaigns.campaign_revisions "
                    "(id,tenant_id,campaign_id,revision_number,kind,channel,"
                    "timezone,send_window_start,send_window_end,sender_key) "
                    "VALUES (:id,:tenant,:campaign,1,'one_time','email','UTC',"
                    ":clock,:clock,'support')"
                ),
                {
                    "id": revision_id,
                    "tenant": tenant,
                    "campaign": campaign_id,
                    "clock": time.min,
                },
            )
        cfg = Config(str(REPO_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        cfg.set_main_option(
            "version_locations", f"{KERNEL_VERSIONS} {CAMPAIGNS_VERSIONS}"
        )
        command.upgrade(cfg, "heads")
        with _tenant_session(app_url, tenant) as db:
            row = db.execute(
                text(
                    "SELECT id,delivery_expires_at "
                    "FROM mod_campaigns.campaign_revisions WHERE id=:id"
                ),
                {"id": revision_id},
            ).one()
            assert row.id == revision_id and row.delivery_expires_at is None
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE mod_campaigns.campaigns SET status='scheduled' WHERE id=:id"
                ),
                {"id": campaign_id},
            )
        with _tenant_session(app_url, tenant) as db:
            with pytest.raises(DBAPIError, match="campaign snapshot is immutable"):
                db.execute(
                    text(
                        "UPDATE mod_campaigns.campaign_revisions "
                        "SET sender_key='changed' WHERE id=:id"
                    ),
                    {"id": revision_id},
                )
            db.rollback()
    finally:
        engine.dispose()


def test_snapshot_guard_rejects_each_snapshot_shape_but_allows_privacy_scrub(
    migrated_scratch: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_scratch
    tenant, _ = _seed_tenants(admin_url)
    with _tenant_session(app_url, tenant) as db:
        campaign = _seed_campaign(db, tenant)
        schedule_campaign(
            db,
            tenant_id=tenant,
            campaign_id=campaign.id,
            timers=FakeTimerPort(),
            idempotency_key="snapshot-schedule",
            idempotency_expires_at=NOW + timedelta(days=7),
            recorded_at=NOW,
        )
        campaign_id = campaign.id
        db.commit()
    statements = (
        "UPDATE mod_campaigns.campaign_revisions "
        "SET sender_key='changed' WHERE campaign_id=:id",
        "UPDATE mod_campaigns.campaign_steps "
        "SET template_slug='changed' WHERE campaign_id=:id",
        "UPDATE mod_campaigns.campaign_audiences "
        "SET eligibility_reason='changed' WHERE campaign_id=:id",
        "UPDATE mod_campaigns.campaign_recipients "
        "SET address='changed@example.test' WHERE campaign_id=:id",
        "DELETE FROM mod_campaigns.campaign_revisions WHERE campaign_id=:id",
        "DELETE FROM mod_campaigns.campaign_steps WHERE campaign_id=:id",
        "DELETE FROM mod_campaigns.campaign_audiences WHERE campaign_id=:id",
        "DELETE FROM mod_campaigns.campaign_recipients WHERE campaign_id=:id",
    )
    for statement in statements:
        with _tenant_session(app_url, tenant) as db:
            with pytest.raises(DBAPIError, match="campaign snapshot is immutable"):
                db.execute(text(statement), {"id": campaign_id})
            db.rollback()
    with _tenant_session(app_url, tenant) as db:
        changed = db.execute(
            text(
                "UPDATE mod_campaigns.campaign_recipients "
                "SET address=NULL,context='{}'::jsonb,scrubbed_at=:now "
                "WHERE campaign_id=:id"
            ),
            {"id": campaign_id, "now": NOW},
        )
        assert changed.rowcount == 1
        db.commit()


def test_live_catalog_proves_forced_rls_and_composite_tenant_contract(
    migrated_scratch: tuple[str, str],
) -> None:
    admin_url, _ = migrated_scratch
    registry = NamespaceRegistry.from_manifests([module])
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        assert audit_live_schemas(conn, registry) == ()
        facts = list(
            conn.execute(
                text(
                    "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity "
                    "FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                    "WHERE n.nspname='mod_campaigns' AND c.relkind='r'"
                )
            )
        )
    engine.dispose()
    assert {row[0] for row in facts} == set(module.tables)
    assert all(row[1] and row[2] for row in facts)


def test_online_role_cannot_read_or_write_across_tenants(
    migrated_scratch: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_scratch
    tenant_a, tenant_b = _seed_tenants(admin_url)
    with _tenant_session(app_url, tenant_a) as db:
        campaign = _seed_campaign(db, tenant_a)
        campaign_tenant_id = campaign.tenant_id
        db.commit()
    with _tenant_session(app_url, tenant_b) as db:
        for model in ALL_MODELS:
            assert db.scalar(select(func.count()).select_from(model)) == 0
        with pytest.raises(DBAPIError):
            create_campaign(
                db,
                tenant_id=tenant_a,
                command=_command("forged"),
                idempotency_key="forged",
                idempotency_expires_at=NOW + timedelta(days=7),
                recorded_at=NOW,
            )
    assert campaign_tenant_id == tenant_a


def test_concurrent_schedule_materializes_one_recipient_step(
    migrated_scratch: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_scratch
    tenant, _ = _seed_tenants(admin_url)
    with _tenant_session(app_url, tenant) as db:
        campaign = _seed_campaign(db, tenant)
        db.commit()
        campaign_id = campaign.id

    def schedule(key: str) -> str:
        with _tenant_session(app_url, tenant) as db:
            try:
                schedule_campaign(
                    db,
                    tenant_id=tenant,
                    campaign_id=campaign_id,
                    timers=FakeTimerPort(),
                    idempotency_key=key,
                    idempotency_expires_at=NOW + timedelta(days=7),
                    recorded_at=NOW,
                )
                db.commit()
                return "scheduled"
            except Exception as exc:  # one serialized loser is expected
                db.rollback()
                return type(exc).__name__

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(schedule, ("schedule-a", "schedule-b")))
    assert outcomes.count("scheduled") == 1
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        count = conn.execute(
            text(
                "SELECT count(*) FROM mod_campaigns.campaign_recipient_steps "
                "WHERE campaign_id=:campaign"
            ),
            {"campaign": campaign_id},
        ).scalar_one()
    engine.dispose()
    assert count == 1


def test_changed_replay_conflicts_on_postgres(
    migrated_scratch: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_scratch
    tenant, _ = _seed_tenants(admin_url)
    with _tenant_session(app_url, tenant) as db:
        first = create_campaign(
            db,
            tenant_id=tenant,
            command=_command(),
            idempotency_key="same-key",
            idempotency_expires_at=NOW + timedelta(days=7),
            recorded_at=NOW,
        )
        db.commit()
        replay = create_campaign(
            db,
            tenant_id=tenant,
            command=_command(),
            idempotency_key="same-key",
            idempotency_expires_at=NOW + timedelta(days=7),
            recorded_at=NOW,
        )
        assert replay.id == first.id
        with pytest.raises(Exception, match="different request"):
            create_campaign(
                db,
                tenant_id=tenant,
                command=CreateCampaign(**{**_command().as_dict(), "name": "different"}),
                idempotency_key="same-key",
                idempotency_expires_at=NOW + timedelta(days=7),
                recorded_at=NOW,
            )


def test_suppression_race_prevents_an_already_scheduled_intent(
    migrated_scratch: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_scratch
    tenant, _ = _seed_tenants(admin_url)
    timers = FakeTimerPort()
    with _tenant_session(app_url, tenant) as db:
        campaign = _seed_campaign(db, tenant)
        schedule_campaign(
            db,
            tenant_id=tenant,
            campaign_id=campaign.id,
            timers=timers,
            idempotency_key="schedule",
            idempotency_expires_at=NOW + timedelta(days=7),
            recorded_at=NOW,
        )
        db.commit()
    with _tenant_session(app_url, tenant) as db:
        suppress(
            db,
            tenant,
            channel="email",
            address="person@example.com",
            reason="complaint",
        )
        db.commit()
    with _tenant_session(app_url, tenant) as db:
        result = accept_due_work(
            db,
            tenant_id=tenant,
            trigger=timers.only_current_trigger(),
            timers=timers,
            renderer=FakeRenderer(),
            senders=FakeSenderResolver(),
            idempotency_key="due",
            idempotency_expires_at=NOW + timedelta(days=7),
            accepted_at=NOW,
        )
        db.commit()
        assert result.status == "suppressed"
        assert (
            db.execute(text("SELECT count(*) FROM public.outbox_events")).scalar_one()
            == 0
        )


def test_a_forged_delayed_step_cannot_skip_its_unresolved_predecessor(
    migrated_scratch: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_scratch
    tenant, _ = _seed_tenants(admin_url)
    timers = FakeTimerPort()
    with _tenant_session(app_url, tenant) as db:
        campaign = _seed_campaign(db, tenant)
        schedule_campaign(
            db,
            tenant_id=tenant,
            campaign_id=campaign.id,
            timers=timers,
            idempotency_key="schedule",
            idempotency_expires_at=NOW + timedelta(days=7),
            recorded_at=NOW,
        )
        db.commit()
        initial = timers.only_current_trigger()
        forged = DueWorkTrigger(
            timer_id=uuid.uuid4(),
            identity=TimerIdentity(
                owner="campaigns",
                entity_kind="recipient_step",
                entity_id=initial.identity.entity_id,
                purpose="delivery_due:1",
            ),
            generation=1,
            due_at=NOW + timedelta(days=1),
            output_event_type="campaigns.recipient_step_due.v1",
        )
        with pytest.raises(SequenceBlocked):
            accept_due_work(
                db,
                tenant_id=tenant,
                trigger=forged,
                timers=timers,
                renderer=FakeRenderer(),
                senders=FakeSenderResolver(),
                idempotency_key="forged-due",
                idempotency_expires_at=NOW + timedelta(days=7),
                accepted_at=NOW + timedelta(days=1),
            )


def test_missing_outbox_publication_is_reported_and_repaired_once(
    migrated_scratch: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_scratch
    tenant, _ = _seed_tenants(admin_url)
    timers = FakeTimerPort()
    with _tenant_session(app_url, tenant) as db:
        campaign = _seed_campaign(db, tenant)
        schedule_campaign(
            db,
            tenant_id=tenant,
            campaign_id=campaign.id,
            timers=timers,
            idempotency_key="schedule",
            idempotency_expires_at=NOW + timedelta(days=7),
            recorded_at=NOW,
        )
        accepted = accept_due_work(
            db,
            tenant_id=tenant,
            trigger=timers.only_current_trigger(),
            timers=timers,
            renderer=FakeRenderer(),
            senders=FakeSenderResolver(),
            idempotency_key="due",
            idempotency_expires_at=NOW + timedelta(days=7),
            accepted_at=NOW,
        )
        db.commit()
        campaign_id = campaign.id
        intent = db.get(CampaignDeliveryIntent, accepted.delivery_intent_id)
        assert intent is not None
        lost_event = intent.outbox_event_id

    admin = create_engine(admin_url)
    with admin.begin() as conn:
        conn.execute(
            text("DELETE FROM public.outbox_events WHERE id=:id"),
            {"id": lost_event},
        )
    admin.dispose()

    with _tenant_session(app_url, tenant) as db:
        drift = report_drift(db, tenant_id=tenant, campaign_id=campaign_id)
        assert drift.missing_publications == (accepted.delivery_intent_id,)
        repaired = repair_missing_publications(
            db,
            tenant_id=tenant,
            campaign_id=campaign_id,
            repaired_at=NOW + timedelta(minutes=1),
        )
        assert repaired == 1
        assert (
            repair_missing_publications(
                db,
                tenant_id=tenant,
                campaign_id=campaign_id,
                repaired_at=NOW + timedelta(minutes=2),
            )
            == 0
        )
        db.commit()
        intent = db.get(CampaignDeliveryIntent, accepted.delivery_intent_id)
        assert intent is not None
        assert intent.dispatch_id == accepted.dispatch_id
        assert intent.outbox_event_id != lost_event


def test_committed_recipient_stop_blocks_transport_and_is_tenant_scoped(
    migrated_scratch: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_scratch
    tenant, other_tenant = _seed_tenants(admin_url)
    with _tenant_session(app_url, tenant) as db:
        campaign = _seed_campaign(db, tenant)
        timers = FakeTimerPort()
        schedule_campaign(
            db,
            tenant_id=tenant,
            campaign_id=campaign.id,
            timers=timers,
            idempotency_key="stop-schedule",
            idempotency_expires_at=NOW + timedelta(days=7),
            recorded_at=NOW,
        )
        result = accept_due_work(
            db,
            tenant_id=tenant,
            trigger=timers.only_current_trigger(),
            timers=timers,
            renderer=FakeRenderer(),
            senders=FakeSenderResolver(),
            idempotency_key="stop-due",
            idempotency_expires_at=NOW + timedelta(days=7),
            accepted_at=NOW,
        )
        assert result.dispatch_id is not None
        snapshot = campaign_snapshot(db, tenant_id=tenant, campaign_id=campaign.id)
        command = StopRecipient(
            recipient_id=snapshot.recipients[0].id,
            reason=RecipientStopReason.QUOTE_REQUEST,
            source_owner="sub.sales",
            source_event_id="quote-request-1",
            recorded_at=NOW + timedelta(minutes=1),
        )
        db.commit()

    with _tenant_session(app_url, tenant) as db:
        assert not stop_recipient(db, tenant_id=tenant, command=command).already_stopped
        db.commit()

    with _tenant_session(app_url, other_tenant) as db:
        assert db.scalar(select(func.count()).select_from(CampaignRecipientStop)) == 0
        with pytest.raises(CampaignNotFound):
            stop_recipient(db, tenant_id=other_tenant, command=command)

    with _tenant_session(app_url, tenant) as db:
        gate = authorize_delivery(
            db,
            tenant_id=tenant,
            dispatch_id=result.dispatch_id,
            evaluated_at=NOW + timedelta(minutes=2),
        )
        assert not gate.allowed and gate.reason == "campaign_recipient_stopped"


def _activate_continuous_campaign(
    db: Session, *, tenant_id: uuid.UUID, timers: FakeTimerPort, deadline: datetime
) -> tuple[uuid.UUID, uuid.UUID]:
    campaign = create_campaign(
        db,
        tenant_id=tenant_id,
        command=replace(
            _command(),
            kind=CampaignKind.CONTINUOUS,
            delivery_expires_at=deadline,
        ),
        idempotency_key="create-continuous",
        idempotency_expires_at=deadline + timedelta(days=1),
        recorded_at=NOW,
    )
    schedule_campaign(
        db,
        tenant_id=tenant_id,
        campaign_id=campaign.id,
        timers=timers,
        idempotency_key="activate-continuous",
        idempotency_expires_at=deadline + timedelta(days=1),
        recorded_at=NOW,
    )
    assert campaign.active_revision_id is not None
    return campaign.id, campaign.active_revision_id


def test_empty_continuous_campaign_closes_on_deadline_trigger(
    migrated_scratch: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_scratch
    tenant, other_tenant = _seed_tenants(admin_url)
    deadline = NOW + timedelta(days=2)
    timers = FakeTimerPort()
    with _tenant_session(app_url, tenant) as db:
        campaign_id, _ = _activate_continuous_campaign(
            db, tenant_id=tenant, timers=timers, deadline=deadline
        )
        db.commit()

    trigger = timers.only_current_trigger()
    assert trigger.due_at == deadline
    with _tenant_session(app_url, tenant) as db:
        with pytest.raises(InvalidTransition, match="deadline is not due"):
            accept_enrollment_deadline(
                db=db,
                tenant_id=tenant,
                campaign_id=campaign_id,
                trigger=trigger,
                timers=timers,
                accepted_at=deadline - timedelta(seconds=1),
            )
    with _tenant_session(app_url, other_tenant) as db:
        with pytest.raises(CampaignNotFound):
            accept_enrollment_deadline(
                db=db,
                tenant_id=other_tenant,
                campaign_id=campaign_id,
                trigger=trigger,
                timers=timers,
                accepted_at=deadline,
            )
    with _tenant_session(app_url, tenant) as db:
        result = accept_enrollment_deadline(
            db=db,
            tenant_id=tenant,
            campaign_id=campaign_id,
            trigger=trigger,
            timers=timers,
            accepted_at=deadline,
        )
        assert result.accepted and not result.replayed
        assert result.status is CampaignStatus.COMPLETED
        db.commit()
    with _tenant_session(app_url, tenant) as db:
        replay = accept_enrollment_deadline(
            db=db,
            tenant_id=tenant,
            campaign_id=campaign_id,
            trigger=trigger,
            timers=timers,
            accepted_at=deadline + timedelta(minutes=1),
        )
        snapshot = campaign_snapshot(db, tenant_id=tenant, campaign_id=campaign_id)
        assert replay.accepted and replay.replayed
        assert snapshot.status is CampaignStatus.COMPLETED


def test_concurrent_continuous_events_enroll_one_recipient_and_schedule_once(
    migrated_scratch: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_scratch
    tenant, other_tenant = _seed_tenants(admin_url)
    deadline = NOW + timedelta(days=2)
    with _tenant_session(app_url, tenant) as db:
        campaign_id, revision_id = _activate_continuous_campaign(
            db, tenant_id=tenant, timers=FakeTimerPort(), deadline=deadline
        )
        db.commit()

    ready = Barrier(2)

    def enroll(key: str) -> tuple[EnrollmentResult, int]:
        timers = FakeTimerPort()
        with _tenant_session(app_url, tenant) as db:
            ready.wait(timeout=10)
            result = enroll_campaign_recipient(
                db=db,
                tenant_id=tenant,
                campaign_id=campaign_id,
                revision_id=revision_id,
                batch=_audience(),
                timers=timers,
                idempotency_key=key,
                idempotency_expires_at=deadline + timedelta(days=1),
                evaluated_at=NOW,
            )
            db.commit()
        return result, len(timers.current_triggers())

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(enroll, ("source-event-1", "source-event-2")))
    assert sum(result.created for result, _ in outcomes) == 1
    assert sum(timer_count for _, timer_count in outcomes) == 1
    recipient_ids = {result.recipient_id for result, _ in outcomes}
    assert len(recipient_ids) == 1

    with _tenant_session(app_url, tenant) as db:
        recipient = db.scalars(select(CampaignRecipient)).one()
        assert recipient.id in recipient_ids
        assert recipient.frozen_at is not None
        step = db.scalars(select(CampaignRecipientStep)).one()
        assert step.recipient_id == recipient.id and step.timer_generation == 1
    with _tenant_session(app_url, other_tenant) as db:
        assert db.scalar(select(func.count()).select_from(CampaignRecipient)) == 0
        assert db.scalar(select(func.count()).select_from(CampaignRecipientStep)) == 0

    with _tenant_session(app_url, tenant) as db:
        batch = _audience()
        second = replace(
            batch.candidates[0],
            source_subject_id="person-2",
            address="second@example.com",
        )
        enrolled = enroll_campaign_recipient(
            db=db,
            tenant_id=tenant,
            campaign_id=campaign_id,
            revision_id=revision_id,
            batch=replace(batch, candidates=(second,)),
            timers=FakeTimerPort(),
            idempotency_key="source-event-3",
            idempotency_expires_at=deadline + timedelta(days=1),
            evaluated_at=NOW,
        )
        assert enrolled.created
        assert db.scalar(select(func.count()).select_from(CampaignRecipient)) == 2
        assert db.scalar(select(func.count()).select_from(CampaignAudience)) == 1
        db.commit()
