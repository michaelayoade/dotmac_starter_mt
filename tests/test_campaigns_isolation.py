"""Real-Postgres canaries for campaign isolation and failure races.

The reference assembly builds but does not compose campaigns. This file creates
a disposable database, composes only the kernel and campaigns lineages, and
drives the online role. SQLite is intentionally not accepted as RLS,
concurrency, or outbox-loss evidence.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time as clock
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

import pytest
from dotmac_campaigns import (
    AudienceBatch,
    AudienceCandidate,
    CampaignError,
    CampaignKind,
    CampaignNotFound,
    CampaignStatus,
    CreateCampaign,
    DeliveryDecision,
    DeliveryState,
    Observation,
    ObservationKind,
    RecipientStopReason,
    SequenceBlocked,
    SequenceStep,
    StopRecipient,
    accept_due_work,
    authorize_delivery,
    campaign_overview,
    campaign_snapshot,
    cancel_campaign,
    create_campaign,
    ingest_audience,
    list_campaign_recipients,
    list_campaigns,
    pause_campaign,
    purge_expired_pii,
    rebuild_counters,
    recipient_timeline,
    record_observation,
    repair_missing_publications,
    report_drift,
    resume_campaign,
    schedule_campaign,
    stop_recipient,
)
from dotmac_campaigns import service as campaigns_service
from dotmac_campaigns.contracts import DueWorkTrigger, TimerIdentity
from dotmac_campaigns.fakes import FakeRenderer, FakeSenderResolver, FakeTimerPort
from dotmac_campaigns.manifest import module
from dotmac_campaigns.models import (
    ALL_MODELS,
    Campaign,
    CampaignDeliveryIntent,
    CampaignRecipient,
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


# ---------------------------------------------------------------------------
# a3 corrections: lock order, races, the ca_0004 expansion and tenant reads.
# ---------------------------------------------------------------------------


def _audience_of(count: int) -> AudienceBatch:
    return AudienceBatch(
        source_owner="test.cohort",
        source_version="v1",
        source_fingerprint="b" * 64,
        eligibility_reason="fixture",
        candidates=tuple(
            AudienceCandidate(
                source_subject_id=f"person-{index}",
                channel="email",
                address=f"person{index}@example.com",
                context={"first_name": f"P{index}"},
                eligibility_reason="fixture",
            )
            for index in range(count)
        ),
    )


def _prepare(
    app_url: str,
    tenant: uuid.UUID,
    code: str,
    *,
    recipients: int = 1,
    published: bool = True,
    paused: bool = False,
    one_step: bool = False,
) -> tuple[uuid.UUID, FakeTimerPort, list[uuid.UUID]]:
    """Commit a campaign (optionally with published intents, optionally paused)."""

    timers = FakeTimerPort()
    command = _command(code)
    if one_step:
        command = replace(command, kind=CampaignKind.ONE_TIME, steps=command.steps[:1])
    dispatches: list[uuid.UUID] = []
    with _tenant_session(app_url, tenant) as db:
        campaign = create_campaign(
            db,
            tenant_id=tenant,
            command=command,
            idempotency_key=f"{code}-create",
            idempotency_expires_at=NOW + timedelta(days=7),
            recorded_at=NOW,
        )
        ingest_audience(
            db,
            tenant_id=tenant,
            campaign_id=campaign.id,
            batch=_audience_of(recipients),
            idempotency_key=f"{code}-audience",
            idempotency_expires_at=NOW + timedelta(days=7),
            evaluated_at=NOW,
        )
        schedule_campaign(
            db,
            tenant_id=tenant,
            campaign_id=campaign.id,
            timers=timers,
            idempotency_key=f"{code}-schedule",
            idempotency_expires_at=NOW + timedelta(days=7),
            recorded_at=NOW,
        )
        if published:
            for index in range(recipients):
                result = accept_due_work(
                    db,
                    tenant_id=tenant,
                    trigger=timers.current_triggers()[0],
                    timers=timers,
                    renderer=FakeRenderer(),
                    senders=FakeSenderResolver(),
                    idempotency_key=f"{code}-due-{index}",
                    idempotency_expires_at=NOW + timedelta(days=7),
                    accepted_at=NOW,
                )
                assert result.dispatch_id is not None
                dispatches.append(result.dispatch_id)
        if paused:
            pause_campaign(db, tenant_id=tenant, campaign_id=campaign.id, paused_at=NOW)
        db.commit()
        return campaign.id, timers, dispatches


def _run_together(
    app_url: str,
    tenant: uuid.UUID,
    actions: list[Callable[[Session], object]],
    *,
    finished: dict[int, float] | None = None,
) -> list[object]:
    """Run each action in its own committed transaction, released together."""

    barrier = threading.Barrier(len(actions))

    def run(index: int, action: Callable[[Session], object]) -> object:
        with _tenant_session(app_url, tenant) as db:
            barrier.wait(timeout=60)
            try:
                value = action(db)
                db.commit()
                if finished is not None:
                    finished[index] = clock.monotonic()
                return value
            except Exception as exc:
                db.rollback()
                return exc

    with ThreadPoolExecutor(max_workers=len(actions)) as pool:
        futures = [
            pool.submit(run, index, action) for index, action in enumerate(actions)
        ]
        return [future.result(timeout=180) for future in futures]


def _assert_no_deadlock(outcomes: list[object]) -> None:
    for outcome in outcomes:
        if isinstance(outcome, BaseException):
            assert "deadlock" not in str(outcome).lower(), outcome
            # A domain refusal is a valid loser; a database error is not.
            assert isinstance(outcome, CampaignError), repr(outcome)


def _race_pair(app_url: str, tenant: uuid.UUID, primary: str, rival: str) -> None:
    code = f"race-{primary}-{rival}"
    published = primary != "accept"
    campaign_id, timers, dispatches = _prepare(
        app_url,
        tenant,
        code,
        published=published,
        paused=rival == "resume",
    )

    # Read before the race: a rival that cancels the timer must not turn this
    # into a fixture failure.
    due_trigger = None if published else timers.only_current_trigger()

    def accept(db: Session) -> object:
        assert due_trigger is not None
        return accept_due_work(
            db,
            tenant_id=tenant,
            trigger=due_trigger,
            timers=timers,
            renderer=FakeRenderer(),
            senders=FakeSenderResolver(),
            idempotency_key=f"{code}-race-due",
            idempotency_expires_at=NOW + timedelta(days=7),
            accepted_at=NOW,
        )

    def observe(db: Session) -> object:
        return record_observation(
            db,
            tenant_id=tenant,
            observation=Observation(
                dispatch_id=dispatches[0],
                kind=ObservationKind.DELIVERY,
                delivery_state=DeliveryState.DELIVERED,
                source_owner="test.transport",
                source_event_id=f"{code}-delivered",
                source_fingerprint=hashlib.sha256(code.encode()).hexdigest(),
                occurred_at=NOW + timedelta(minutes=1),
            ),
            timers=timers,
            idempotency_expires_at=NOW + timedelta(days=7),
            recorded_at=NOW + timedelta(minutes=1),
        )

    def gate(db: Session) -> object:
        return authorize_delivery(
            db,
            tenant_id=tenant,
            dispatch_id=dispatches[0],
            evaluated_at=NOW + timedelta(minutes=1),
        )

    def cancel(db: Session) -> object:
        return cancel_campaign(
            db,
            tenant_id=tenant,
            campaign_id=campaign_id,
            timers=timers,
            reason="race",
            cancelled_at=NOW + timedelta(minutes=1),
        )

    def resume(db: Session) -> object:
        return resume_campaign(
            db,
            tenant_id=tenant,
            campaign_id=campaign_id,
            timers=timers,
            resumed_at=NOW + timedelta(minutes=1),
        )

    def purge(db: Session) -> object:
        return purge_expired_pii(
            db,
            tenant_id=tenant,
            before=NOW + timedelta(days=31),
            limit=10,
            scrubbed_at=NOW + timedelta(minutes=1),
        )

    actions = {
        "accept": accept,
        "observe": observe,
        "gate": gate,
        "cancel": cancel,
        "resume": resume,
        "purge": purge,
    }
    outcomes = _run_together(app_url, tenant, [actions[primary], actions[rival]])
    _assert_no_deadlock(outcomes)
    with _tenant_session(app_url, tenant) as db:
        drift = report_drift(db, tenant_id=tenant, campaign_id=campaign_id)
        assert not drift.has_drift, (code, dict(drift.fields))


def test_every_writer_takes_locks_in_one_order_without_deadlock(
    migrated_scratch: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_scratch
    tenant, _ = _seed_tenants(admin_url)
    for primary in ("accept", "observe", "gate"):
        for rival in ("cancel", "resume", "purge"):
            _race_pair(app_url, tenant, primary, rival)


def test_pause_raced_against_the_gate_is_never_allowed_after_the_pause(
    migrated_scratch: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_scratch
    tenant, _ = _seed_tenants(admin_url)
    campaign_id, _, dispatches = _prepare(app_url, tenant, "pause-race")
    decided: list[float] = []
    finished: dict[int, float] = {}

    def gate(db: Session) -> object:
        result = authorize_delivery(
            db,
            tenant_id=tenant,
            dispatch_id=dispatches[0],
            evaluated_at=NOW + timedelta(minutes=1),
        )
        # Taken while the gate still holds the campaign lock, before its commit.
        decided.append(clock.monotonic())
        return result

    def pause(db: Session) -> object:
        return pause_campaign(
            db, tenant_id=tenant, campaign_id=campaign_id, paused_at=NOW
        )

    outcomes = _run_together(app_url, tenant, [gate, pause], finished=finished)
    _assert_no_deadlock(outcomes)
    result = outcomes[0]
    assert not isinstance(result, BaseException), repr(result)
    assert result.decision in {DeliveryDecision.ALLOWED, DeliveryDecision.HELD}
    if result.decision is DeliveryDecision.ALLOWED:
        # The pause could only commit after the gate released the lock.
        assert decided[0] < finished[1]
    # Whichever won, the pause is in force afterwards and the gate now holds.
    with _tenant_session(app_url, tenant) as db:
        later = authorize_delivery(
            db,
            tenant_id=tenant,
            dispatch_id=dispatches[0],
            evaluated_at=NOW + timedelta(minutes=2),
        )
        assert later.decision is DeliveryDecision.HELD and not later.allowed
        db.commit()


def test_concurrent_observations_on_the_last_two_steps_complete_once(
    migrated_scratch: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_scratch
    tenant, _ = _seed_tenants(admin_url)
    campaign_id, timers, dispatches = _prepare(
        app_url, tenant, "last-two", recipients=2, one_step=True
    )

    def observe(index: int) -> Callable[[Session], object]:
        def run(db: Session) -> object:
            return record_observation(
                db,
                tenant_id=tenant,
                observation=Observation(
                    dispatch_id=dispatches[index],
                    kind=ObservationKind.DELIVERY,
                    delivery_state=DeliveryState.DELIVERED,
                    source_owner="test.transport",
                    source_event_id=f"last-two-{index}",
                    source_fingerprint=hashlib.sha256(
                        f"last-two-{index}".encode()
                    ).hexdigest(),
                    occurred_at=NOW + timedelta(minutes=1),
                ),
                timers=timers,
                idempotency_expires_at=NOW + timedelta(days=7),
                recorded_at=NOW + timedelta(minutes=1),
            )

        return run

    outcomes = _run_together(app_url, tenant, [observe(0), observe(1)])
    assert not [o for o in outcomes if isinstance(o, BaseException)], outcomes
    with _tenant_session(app_url, tenant) as db:
        snapshot = campaign_snapshot(db, tenant_id=tenant, campaign_id=campaign_id)
        assert snapshot.status is CampaignStatus.COMPLETED
        assert snapshot.counters.delivered == 2 and snapshot.counters.pending == 0
        assert not report_drift(db, tenant_id=tenant, campaign_id=campaign_id).has_drift
        campaign = db.get(Campaign, campaign_id)
        assert campaign is not None and campaign.completed_at is not None


@pytest.mark.parametrize("migrated_scratch", ["ca_0003_recipient_stop"], indirect=True)
def test_html_expansion_keeps_a_populated_intent_and_stays_tenant_scoped(
    migrated_scratch: tuple[str, str],
) -> None:
    from alembic import command
    from alembic.config import Config

    admin_url, app_url = migrated_scratch
    tenant, other = _seed_tenants(admin_url)
    ids = {name: uuid.uuid4() for name in ("campaign", "revision", "step")}
    ids.update({name: uuid.uuid4() for name in ("audience", "recipient", "row")})
    ids.update({"intent": uuid.uuid4(), "dispatch": uuid.uuid4()})
    engine = create_engine(admin_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO mod_campaigns.campaigns "
                    "(id,tenant_id,code,name,status,scheduled_at,"
                    "evidence_expires_at,pii_expires_at) "
                    "VALUES (:campaign,:tenant,'legacy','Legacy','draft',"
                    ":now,:later,:later)"
                ),
                {
                    **ids,
                    "tenant": tenant,
                    "now": NOW,
                    "later": NOW + timedelta(days=30),
                },
            )
            conn.execute(
                text(
                    "INSERT INTO mod_campaigns.campaign_revisions "
                    "(id,tenant_id,campaign_id,revision_number,kind,channel,"
                    "timezone,send_window_start,send_window_end,sender_key) "
                    "VALUES (:revision,:tenant,:campaign,1,'one_time','email','UTC',"
                    ":clock,:clock,'support')"
                ),
                {**ids, "tenant": tenant, "clock": time.min},
            )
            conn.execute(
                text(
                    "INSERT INTO mod_campaigns.campaign_steps "
                    "(id,tenant_id,campaign_id,revision_id,position,delay_seconds,"
                    "template_slug,template_channel,advance_on) "
                    "VALUES (:step,:tenant,:campaign,:revision,0,0,'welcome',"
                    "'email','[\"delivered\"]')"
                ),
                {**ids, "tenant": tenant},
            )
            conn.execute(
                text(
                    "INSERT INTO mod_campaigns.campaign_audiences "
                    "(id,tenant_id,campaign_id,source_owner,source_version,"
                    "source_fingerprint,eligibility_reason,request_fingerprint) "
                    "VALUES (:audience,:tenant,:campaign,'legacy','v1',:digest,"
                    "'fixture',:digest)"
                ),
                {**ids, "tenant": tenant, "digest": "c" * 64},
            )
            conn.execute(
                text(
                    "INSERT INTO mod_campaigns.campaign_recipients "
                    "(id,tenant_id,campaign_id,audience_id,source_owner,"
                    "source_subject_id,channel,address,address_hash,context,"
                    "eligibility_reason,snapshot_fingerprint,pii_expires_at) "
                    "VALUES (:recipient,:tenant,:campaign,:audience,'legacy','p1',"
                    "'email','legacy@example.test',:digest,'{}','fixture',:digest,"
                    ":later)"
                ),
                {
                    **ids,
                    "tenant": tenant,
                    "digest": "d" * 64,
                    "later": NOW + timedelta(days=30),
                },
            )
            conn.execute(
                text(
                    "INSERT INTO mod_campaigns.campaign_recipient_steps "
                    "(id,tenant_id,campaign_id,recipient_id,step_id,position,"
                    "status,delivery_state,due_at) "
                    "VALUES (:row,:tenant,:campaign,:recipient,:step,0,"
                    "'intent_published','intent_published',:now)"
                ),
                {**ids, "tenant": tenant, "now": NOW},
            )
            conn.execute(
                text(
                    "INSERT INTO mod_campaigns.campaign_delivery_intents "
                    "(id,tenant_id,campaign_id,recipient_step_id,dispatch_id,"
                    "request_fingerprint,channel,address,address_hash,sender_key,"
                    "sender_address,sender_display_name,sender_fingerprint,"
                    "template_revision,rendered_subject,rendered_body,"
                    "rendered_fingerprint,outbox_event_id,published_at,"
                    "pii_expires_at) "
                    "VALUES (:intent,:tenant,:campaign,:row,:dispatch,:digest,"
                    "'email','legacy@example.test',:digest,'support',"
                    "'support@example.test','Support',:digest,'welcome:1','Hello',"
                    "'Body',:digest,:event,:now,:later)"
                ),
                {
                    **ids,
                    "tenant": tenant,
                    "digest": "e" * 64,
                    "event": uuid.uuid4(),
                    "now": NOW,
                    "later": NOW + timedelta(days=30),
                },
            )
        before = _intent_columns(engine, ids["intent"])
        assert "rendered_html" not in before

        cfg = Config(str(REPO_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        cfg.set_main_option(
            "version_locations", f"{KERNEL_VERSIONS} {CAMPAIGNS_VERSIONS}"
        )
        command.upgrade(cfg, "heads")

        after = _intent_columns(engine, ids["intent"])
        assert after.pop("rendered_html") is None
        assert after == before
        with _tenant_session(app_url, tenant) as db:
            changed = db.execute(
                text(
                    "UPDATE mod_campaigns.campaign_delivery_intents "
                    "SET rendered_html='<p>Hi</p>' WHERE id=:id"
                ),
                {"id": ids["intent"]},
            )
            assert changed.rowcount == 1
            html = db.execute(
                text(
                    "SELECT rendered_html FROM mod_campaigns.campaign_delivery_intents"
                )
            ).scalar_one()
            assert html == "<p>Hi</p>"
            db.commit()
        with _tenant_session(app_url, other) as db:
            assert (
                db.execute(
                    text("SELECT count(*) FROM mod_campaigns.campaign_delivery_intents")
                ).scalar_one()
                == 0
            )
            hidden = db.execute(
                text(
                    "UPDATE mod_campaigns.campaign_delivery_intents "
                    "SET rendered_html='<p>other</p>' WHERE id=:id"
                ),
                {"id": ids["intent"]},
            )
            assert hidden.rowcount == 0
    finally:
        engine.dispose()


def _intent_columns(engine: object, intent_id: uuid.UUID) -> dict[str, object]:
    with engine.connect() as conn:  # type: ignore[attr-defined]
        row = conn.execute(
            text("SELECT * FROM mod_campaigns.campaign_delivery_intents WHERE id=:id"),
            {"id": intent_id},
        ).one()
    return dict(row._mapping)


def test_new_reads_return_nothing_across_tenants(
    migrated_scratch: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_scratch
    tenant_a, tenant_b = _seed_tenants(admin_url)
    campaign_id, _, _ = _prepare(app_url, tenant_a, "reads", recipients=2)
    with _tenant_session(app_url, tenant_a) as db:
        recipient_id = db.scalar(
            select(CampaignRecipient.id).where(
                CampaignRecipient.campaign_id == campaign_id
            )
        )
        assert recipient_id is not None
        assert len(list_campaigns(db, tenant_id=tenant_a).items) == 1
        assert (
            len(
                list_campaign_recipients(
                    db, tenant_id=tenant_a, campaign_id=campaign_id
                ).items
            )
            == 2
        )
    with _tenant_session(app_url, tenant_b) as db:
        assert list_campaigns(db, tenant_id=tenant_b).items == ()
        with pytest.raises(CampaignNotFound):
            campaign_overview(db, tenant_id=tenant_b, campaign_id=campaign_id)
        with pytest.raises(CampaignNotFound):
            list_campaign_recipients(db, tenant_id=tenant_b, campaign_id=campaign_id)
        with pytest.raises(CampaignNotFound):
            recipient_timeline(db, tenant_id=tenant_b, recipient_id=recipient_id)


# ---------------------------------------------------------------------------
# Fix round: counter rebuild takes the campaign lock; resume orders by intent id.
# Overlap is forced with events and observed in pg_locks, never with sleeps alone.
# ---------------------------------------------------------------------------


def _in_tx(
    app_url: str,
    tenant: uuid.UUID,
    action: Callable[[Session], object],
) -> object:
    """Run one committed transaction with bounded lock and statement timeouts."""

    with _tenant_session(app_url, tenant) as db:
        db.execute(text("SET lock_timeout = '30s'"))
        db.execute(text("SET statement_timeout = '90s'"))
        try:
            value = action(db)
            db.commit()
            return value
        except Exception as exc:
            db.rollback()
            return exc


def _wait_until_a_lock_is_waiting(admin_url: str, *, timeout: float = 30.0) -> None:
    engine = create_engine(admin_url)
    deadline = clock.monotonic() + timeout
    try:
        while clock.monotonic() < deadline:
            with engine.connect() as conn:
                waiting = conn.execute(
                    text("SELECT count(*) FROM pg_locks WHERE NOT granted")
                ).scalar_one()
            if waiting:
                return
            clock.sleep(0.05)
    finally:
        engine.dispose()
    raise AssertionError("no transaction ever waited on a lock")


def _observe_delivered(
    db: Session,
    tenant: uuid.UUID,
    timers: FakeTimerPort,
    dispatch_id: uuid.UUID,
    key: str,
) -> object:
    return record_observation(
        db,
        tenant_id=tenant,
        observation=Observation(
            dispatch_id=dispatch_id,
            kind=ObservationKind.DELIVERY,
            delivery_state=DeliveryState.DELIVERED,
            source_owner="test.transport",
            source_event_id=key,
            source_fingerprint=hashlib.sha256(key.encode()).hexdigest(),
            occurred_at=NOW + timedelta(minutes=1),
        ),
        timers=timers,
        idempotency_expires_at=NOW + timedelta(days=7),
        recorded_at=NOW + timedelta(minutes=1),
    )


def _assert_completed_without_drift(
    app_url: str, tenant: uuid.UUID, campaign_id: uuid.UUID
) -> None:
    with _tenant_session(app_url, tenant) as db:
        drift = report_drift(db, tenant_id=tenant, campaign_id=campaign_id)
        assert not drift.has_drift, (dict(drift.fields), drift.missing_publications)
        campaign = db.get(Campaign, campaign_id)
        assert campaign is not None
        assert campaign.status == CampaignStatus.COMPLETED.value


def test_a_rebuild_waits_for_an_uncommitted_settle_and_leaves_no_drift(
    migrated_scratch: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_scratch
    tenant, _ = _seed_tenants(admin_url)
    campaign_id, timers, dispatches = _prepare(
        app_url, tenant, "h1-rebuild", one_step=True
    )
    settled = threading.Event()
    release = threading.Event()

    def worker(db: Session) -> object:
        _observe_delivered(db, tenant, timers, dispatches[0], "h1-rebuild-delivered")
        settled.set()
        assert release.wait(60), "the rebuild was never observed waiting"
        return "settled"

    def rebuild(db: Session) -> object:
        assert settled.wait(60)
        return rebuild_counters(
            db,
            tenant_id=tenant,
            campaign_id=campaign_id,
            rebuilt_at=NOW + timedelta(minutes=2),
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        worker_future = pool.submit(_in_tx, app_url, tenant, worker)
        rebuild_future = pool.submit(_in_tx, app_url, tenant, rebuild)
        try:
            assert settled.wait(60)
            _wait_until_a_lock_is_waiting(admin_url)
            # The rebuild must be queued behind the uncommitted settle.
            assert not rebuild_future.done()
        finally:
            release.set()
        outcomes = [worker_future.result(120), rebuild_future.result(120)]

    assert not [o for o in outcomes if isinstance(o, BaseException)], outcomes
    _assert_completed_without_drift(app_url, tenant, campaign_id)


def test_a_schedule_replay_cannot_invert_the_lock_order_against_a_worker(
    migrated_scratch: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    admin_url, app_url = migrated_scratch
    tenant, _ = _seed_tenants(admin_url)
    campaign_id, timers, dispatches = _prepare(
        app_url, tenant, "h1-replay", one_step=True
    )
    at_counter = threading.Event()
    release = threading.Event()
    real_bump = campaigns_service._bump_counters

    def paused_bump(*args: object, **kwargs: object) -> object:
        if threading.current_thread().name.startswith("camp-a3-worker"):
            # The worker holds the campaign lock and is about to want the
            # counter row; hold it there until the replay is queued.
            at_counter.set()
            assert release.wait(60), "the replay was never observed waiting"
        return real_bump(*args, **kwargs)

    monkeypatch.setattr(campaigns_service, "_bump_counters", paused_bump)

    def worker(db: Session) -> object:
        return _observe_delivered(
            db, tenant, timers, dispatches[0], "h1-replay-delivered"
        )

    def replay(db: Session) -> object:
        assert at_counter.wait(60)
        return schedule_campaign(
            db,
            tenant_id=tenant,
            campaign_id=campaign_id,
            timers=timers,
            idempotency_key="h1-replay-schedule",
            idempotency_expires_at=NOW + timedelta(days=7),
            recorded_at=NOW + timedelta(minutes=2),
        )

    with (
        ThreadPoolExecutor(max_workers=1, thread_name_prefix="camp-a3-worker") as one,
        ThreadPoolExecutor(max_workers=1, thread_name_prefix="camp-a3-replay") as two,
    ):
        worker_future = one.submit(_in_tx, app_url, tenant, worker)
        replay_future = two.submit(_in_tx, app_url, tenant, replay)
        try:
            assert at_counter.wait(60)
            _wait_until_a_lock_is_waiting(admin_url)
            assert not replay_future.done()
        finally:
            release.set()
        outcomes = [worker_future.result(120), replay_future.result(120)]

    for outcome in outcomes:
        if isinstance(outcome, BaseException):
            assert "deadlock" not in str(outcome).lower(), outcome
    assert not [o for o in outcomes if isinstance(o, BaseException)], outcomes
    _assert_completed_without_drift(app_url, tenant, campaign_id)


def _resume_against_purge_round(app_url: str, tenant: uuid.UUID, code: str) -> None:
    campaign_id, timers, dispatches = _prepare(
        app_url, tenant, code, recipients=8, paused=True
    )
    with _tenant_session(app_url, tenant) as db:
        for dispatch_id in dispatches:
            held = authorize_delivery(
                db,
                tenant_id=tenant,
                dispatch_id=dispatch_id,
                evaluated_at=NOW + timedelta(minutes=1),
            )
            assert held.decision is DeliveryDecision.HELD
        db.commit()

    def resume(db: Session) -> object:
        return resume_campaign(
            db,
            tenant_id=tenant,
            campaign_id=campaign_id,
            timers=timers,
            resumed_at=NOW + timedelta(minutes=5),
        )

    def purge(db: Session) -> object:
        return purge_expired_pii(
            db,
            tenant_id=tenant,
            before=NOW + timedelta(days=31),
            limit=100,
            scrubbed_at=NOW + timedelta(minutes=5),
        )

    outcomes = _run_together(app_url, tenant, [resume, purge])
    _assert_no_deadlock(outcomes)
    assert not isinstance(outcomes[0], BaseException), repr(outcomes[0])
    with _tenant_session(app_url, tenant) as db:
        drift = report_drift(db, tenant_id=tenant, campaign_id=campaign_id)
        assert not drift.has_drift, (code, dict(drift.fields))


def test_resume_raced_against_the_purge_over_many_held_intents_does_not_deadlock(
    migrated_scratch: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_scratch
    tenant, _ = _seed_tenants(admin_url)
    for round_number in range(6):
        _resume_against_purge_round(app_url, tenant, f"m2-{round_number}")
