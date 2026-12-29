"""PostgreSQL proofs for authority limits, on an invented process.

What SQLite cannot show: two votes at once cannot both fit inside a budget that
holds only one, limits are invisible between companies, and `ap_0007`.
"""

from __future__ import annotations

import os
import threading
import uuid
from datetime import UTC
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotmac_approvals import (
    DecisionAction,
    Definition,
    Fact,
    FactKind,
    LimitPeriod,
    OverAuthorityLimit,
    ProcessDeclaration,
    Shown,
    Step,
    StepKind,
    Who,
    WhoKind,
    get_run,
    list_authority_limits,
    record_vote,
    set_authority_limit,
    start_run,
    versions_dir,
)
from dotmac_approvals import module as approvals
from dotmac_kernel import display, source_applications
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.money import Money, currency
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from tests.owner_scratch import owner_scratch_database

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_MIGRATION_DATABASE_URL", "").startswith("postgresql"),
    reason="requires TEST_MIGRATION_DATABASE_URL (the owner) pointing at Postgres",
)

ROOT = Path(__file__).resolve().parent.parent
ADMIN, NIA, OMAR = (uuid.uuid4() for _ in range(3))
DIGEST = "sha256:" + "d" * 64

GRANT = ProcessDeclaration(
    code="shelter.grant",
    subject_type="shelter.grant",
    facts=(Fact("sum", FactKind.AMOUNT),),
    own_people=("applicant",),
    commands=("shelter.grants.pay",),
    act_permission="shelter.grants.decide",
    limited_fact="sum",
    default_definition=Definition(
        otherwise=(
            Step(StepKind.APPROVAL, "Trustee", (Who(WhoKind.PERSON, str(OMAR)),)),
        )
    ),
)


class Shelter:
    def holds(self, person_id: uuid.UUID, permission: str) -> bool:
        return True

    def holders(self, permission: str) -> frozenset[uuid.UUID]:
        return frozenset()

    def person_exists(self, person_id: uuid.UUID) -> bool:
        return True

    def role_holds(self, role: str, permission: str) -> bool:
        return True

    def role_members(self, role: str) -> frozenset[uuid.UUID] | None:
        return None

    def line_above(self, person_id: uuid.UUID) -> tuple[uuid.UUID, ...]:
        return ()


def _config():
    from alembic.config import Config

    kernel = ROOT / "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions"
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    config.set_main_option("version_locations", f"{kernel} {versions_dir()}")
    config.attributes["module_plane_selections"] = (
        ModulePlaneSelection(module="approvals", planes=(ModulePlane.TENANT,)),
    )
    return config


def _migrate(url: str, run, revision: str) -> None:
    previous = os.environ.get("MIGRATION_DATABASE_URL")
    os.environ["MIGRATION_DATABASE_URL"] = url
    try:
        run(_config(), revision)
    finally:
        if previous is None:
            os.environ.pop("MIGRATION_DATABASE_URL", None)
        else:
            os.environ["MIGRATION_DATABASE_URL"] = previous


@pytest.fixture(scope="module")
def admin():
    from alembic import command

    with owner_scratch_database("authority") as url:
        _migrate(url, command.upgrade, "heads")
        engine = create_engine(url)
        yield engine
        engine.dispose()


@pytest.fixture(autouse=True)
def _host(monkeypatch: pytest.MonkeyPatch, kept_catalogues: None) -> None:
    monkeypatch.setattr(source_applications, "_host_application", "starter")
    monkeypatch.setattr(
        display, "load_display", lambda db, tenant_id: SimpleNamespace(timezone=UTC)
    )
    install_audit_actions(AuditActionRegistry.from_manifests([approvals]))


def _company(admin) -> uuid.UUID:
    tenant = uuid.uuid4()
    with admin.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO tenants (id, slug, name, is_active) "
                "VALUES (:t, :slug, 'Co', true)"
            ),
            {"t": tenant, "slug": f"co-{tenant.hex[:8]}"},
        )
    return tenant


def _session(admin, tenant: uuid.UUID) -> Session:
    session = Session(admin)
    session.execute(text("SET LOCAL ROLE app_user"))
    session.execute(
        text("SELECT set_config('app.current_tenant', :t, true)"),
        {"t": str(tenant)},
    )
    return session


def _naira(amount: str) -> Money:
    return Money.of(amount, currency("NGN"))


def _submit(admin, tenant: uuid.UUID) -> uuid.UUID:
    with _session(admin, tenant) as db:
        run = start_run(
            db,
            tenant_id=tenant,
            declaration=GRANT,
            subject_id=str(uuid.uuid4()),
            content_digest=DIGEST,
            command="shelter.grants.pay",
            submitted_by=NIA,
            own_people={"applicant": NIA},
            facts={"sum": _naira("100")},
            idempotency_key=str(uuid.uuid4()),
            people=Shelter(),
        )
        db.commit()
    return run.id


def _vote(db: Session, tenant: uuid.UUID, run_id: uuid.UUID) -> None:
    record_vote(
        db,
        tenant_id=tenant,
        declaration=GRANT,
        subject_id=get_run(db, tenant_id=tenant, run_id=run_id).subject_id,
        shown=Shown(run_id, DIGEST, 1),
        actor_id=OMAR,
        vote=DecisionAction.APPROVE,
        people=Shelter(),
    )


def _limit(admin, tenant: uuid.UUID, amount: str) -> None:
    with _session(admin, tenant) as db:
        set_authority_limit(
            db,
            tenant_id=tenant,
            declaration=GRANT,
            holder=Who(WhoKind.PERSON, str(OMAR)),
            period=LimitPeriod.WEEK,
            amount=_naira(amount),
            set_by=ADMIN,
            people=Shelter(),
        )
        db.commit()


def test_two_votes_at_once_cannot_both_fit_one_budget(admin) -> None:
    tenant = _company(admin)
    _limit(admin, tenant, "150")
    first, second = _submit(admin, tenant), _submit(admin, tenant)
    failures: list[BaseException] = []

    def later() -> None:
        with _session(admin, tenant) as db:
            db.execute(text("SET LOCAL lock_timeout = '20s'"))
            try:
                _vote(db, tenant, second)
                db.commit()
            except BaseException as error:  # reported below
                failures.append(error)

    with _session(admin, tenant) as db:
        _vote(db, tenant, first)
        thread = threading.Thread(target=later)
        thread.start()
        thread.join(timeout=1.0)
        assert thread.is_alive(), "the second vote did not wait"
        db.commit()
    thread.join(timeout=30)
    assert not thread.is_alive()
    assert [type(error) for error in failures] == [OverAuthorityLimit], failures


def test_another_company_has_no_such_limit(admin) -> None:
    tenant, other = _company(admin), _company(admin)
    _limit(admin, tenant, "1")
    with _session(admin, other) as db:
        assert list_authority_limits(db, tenant_id=tenant, declaration=GRANT) == ()


def test_a_downgrade_that_would_drop_limits_is_refused(admin) -> None:
    url = admin.url.render_as_string(hide_password=False)
    from alembic import command

    _limit(admin, _company(admin), "1")
    with pytest.raises(RuntimeError, match="authority limits exist"):
        _migrate(url, command.downgrade, "ap_0006_processes")
