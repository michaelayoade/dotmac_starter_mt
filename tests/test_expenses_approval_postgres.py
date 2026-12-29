"""PostgreSQL proofs for numbered, approved expense claims.

What SQLite cannot show: the claim number series, row security between
companies for a claim and its run, the two-row lock order, and `ex_0003`.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from dotmac_approvals import (
    DecisionAction,
    RunNotFound,
    RunState,
    Shown,
    get_run,
)
from dotmac_approvals import module as approvals
from dotmac_approvals import versions_dir as approvals_versions
from dotmac_approvals.definition_checks import check_shape
from dotmac_approvals.migrations import second_approver
from dotmac_approvals.process_contracts import definition_from_document
from dotmac_expenses import (
    AttachStoredReceipt,
    ClaimLineDraft,
    CreateCategory,
    CreateClaim,
    PolicyContext,
    attach_stored_receipt,
    cancel_claim_approval,
    create_category,
    create_claim,
    second,
    submit_claim_for_approval,
    vote_on_claim,
)
from dotmac_expenses import versions_dir as expenses_versions
from dotmac_expenses.approval import CLAIM_PROCESS
from dotmac_expenses.manifest import module as expenses
from dotmac_expenses.models import ExpenseClaim
from dotmac_files import versions_dir as files_versions
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_numbering import versions_dir as numbering_versions
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from tests.expense_flow import sign_in
from tests.owner_scratch import owner_scratch_database
from tests.process_catalogues import restored_process_catalogues

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_MIGRATION_DATABASE_URL", "").startswith("postgresql"),
    reason="requires TEST_MIGRATION_DATABASE_URL (the owner) pointing at Postgres",
)

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)


class Organisation:
    def __init__(self, claimant: uuid.UUID, manager: uuid.UUID) -> None:
        self.claimant, self.manager = claimant, manager

    def holds(self, person_id: uuid.UUID, permission: str) -> bool:
        return person_id == self.manager or permission.startswith("approvals.")

    def holders(self, permission: str) -> frozenset[uuid.UUID]:
        return frozenset({self.manager})

    def person_exists(self, person_id: uuid.UUID) -> bool:
        return person_id in (self.claimant, self.manager)

    def role_holds(self, role: str, permission: str) -> bool:
        return True

    def role_members(self, role: str) -> frozenset[uuid.UUID] | None:
        return None

    def line_above(self, person_id: uuid.UUID) -> tuple[uuid.UUID, ...]:
        return () if self.manager is None else (self.manager,)


@pytest.fixture(autouse=True)
def _one_approver(monkeypatch: pytest.MonkeyPatch) -> None:
    """These say what one step does; two are test_expense_secondary_approver."""
    monkeypatch.setattr(second, "needed", stand_in(second.needed, lambda *_: False))


@pytest.fixture(scope="module")
def admin():
    from alembic import command
    from alembic.config import Config

    kernel = ROOT / "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions"
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    config.set_main_option(
        "version_locations",
        " ".join(
            str(path)
            for path in (
                kernel,
                files_versions(),
                approvals_versions(),
                numbering_versions(),
                expenses_versions(),
            )
        ),
    )
    config.attributes["module_plane_selections"] = tuple(
        ModulePlaneSelection(module=name, planes=(ModulePlane.TENANT,))
        for name in ("files", "approvals", "numbering")
    )
    previous = os.environ.get("MIGRATION_DATABASE_URL")
    with owner_scratch_database("expenses_approval") as url:
        os.environ["MIGRATION_DATABASE_URL"] = url
        try:
            command.upgrade(config, "heads")
        finally:
            if previous is None:
                os.environ.pop("MIGRATION_DATABASE_URL", None)
            else:
                os.environ["MIGRATION_DATABASE_URL"] = previous
        engine = create_engine(url)
        yield engine
        engine.dispose()


@pytest.fixture(scope="module", autouse=True)
def _audit_actions() -> Iterator[None]:
    import app.main  # noqa: F401 -- its own install must not be undone afterwards

    with restored_process_catalogues():
        install_audit_actions(AuditActionRegistry.from_manifests([approvals, expenses]))
        yield


@pytest.fixture
def company(admin) -> Iterator[tuple[uuid.UUID, Organisation]]:
    tenant, claimant, manager = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with admin.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO tenants (id, slug, name, is_active) "
                "VALUES (:t, :slug, 'Co', true)"
            ),
            {"t": tenant, "slug": f"co-{tenant.hex[:8]}"},
        )
        connection.execute(
            text(
                "INSERT INTO parties (id, tenant_id, party_type, display_name) "
                "VALUES (:p, :t, 'person', 'Ada')"
            ),
            {"p": claimant, "t": tenant},
        )
        connection.execute(
            text(
                "INSERT INTO party_persons (party_id, first_name, last_name) "
                "VALUES (:p, 'Ada', 'L')"
            ),
            {"p": claimant},
        )
    yield tenant, Organisation(claimant, manager)


def _session(admin, tenant: uuid.UUID) -> Session:
    """A session under row security, as the application's role."""
    session = sessionmaker(bind=admin)()
    _tenant(session, tenant)
    sign_in(session, tenant)
    return session


def _tenant(session: Session, tenant: uuid.UUID) -> None:
    session.execute(text("SET LOCAL ROLE app_user"))
    session.execute(
        text("SELECT set_config('app.current_tenant', :t, true)"),
        {"t": str(tenant)},
    )


def _claim(db: Session, tenant: uuid.UUID, org: Organisation) -> ExpenseClaim:
    scope = TenantScope(tenant)
    category = create_category(
        db,
        scope=scope,
        command=CreateCategory(code=f"c{uuid.uuid4().hex[:6]}", name="Fuel"),
    )
    return create_claim(
        db,
        scope=scope,
        command=CreateClaim(
            reference=None,
            claimant_party_id=org.claimant,
            purpose="Fuel",
            claim_date=date(2026, 12, 22),
            currency_code="NGN",
            lines=(
                ClaimLineDraft(
                    category_id=category.id,
                    description="Diesel",
                    claimed_amount=Decimal("10.00"),
                    expense_date=date(2026, 12, 20),
                ),
            ),
        ),
        actor_reference="person:ada",
        recorded_at=NOW,
    )


def _submit(db: Session, tenant: uuid.UUID, org: Organisation, claim_id) -> None:
    submit_claim_for_approval(
        db,
        scope=TenantScope(tenant),
        claim_id=claim_id,
        context=PolicyContext(),
        actor_party_id=org.claimant,
        actor_reference="person:ada",
        submitted_at=NOW,
        people=org,
    )


def _shown(db: Session, tenant: uuid.UUID, claim_id: uuid.UUID) -> Shown:
    run_id = db.scalar(
        select(ExpenseClaim.approval_run_id).where(ExpenseClaim.id == claim_id)
    )
    assert run_id is not None
    return get_run(db, tenant_id=tenant, run_id=run_id).shown


def _vote(
    db: Session,
    tenant: uuid.UUID,
    org: Organisation,
    claim_id,
    shown: Shown | None = None,
):
    return vote_on_claim(
        db,
        scope=TenantScope(tenant),
        claim_id=claim_id,
        shown=shown or _shown(db, tenant, claim_id),
        vote=DecisionAction.APPROVE,
        context=PolicyContext(),
        actor_party_id=org.manager,
        actor_reference="person:bola",
        decided_at=NOW,
        people=org,
    )


def _cancel(db: Session, tenant: uuid.UUID, org: Organisation, claim_id) -> None:
    cancel_claim_approval(
        db,
        scope=TenantScope(tenant),
        claim_id=claim_id,
        actor_party_id=org.claimant,
        actor_reference="person:ada",
        cancelled_at=NOW,
        reason="not needed",
    )


def _submitted(admin, tenant: uuid.UUID, org: Organisation) -> uuid.UUID:
    with _session(admin, tenant) as db:
        claim_id = _claim(db, tenant, org).id
        _submit(db, tenant, org, claim_id)
        db.commit()
    return claim_id


def test_claims_are_numbered_per_company_and_approved(admin, company) -> None:
    tenant, org = company
    with _session(admin, tenant) as db:
        first, second = _claim(db, tenant, org), _claim(db, tenant, org)
        assert (first.reference, second.reference) == (
            "EXP-2026-000001",
            "EXP-2026-000002",
        )
        _submit(db, tenant, org, first.id)
        run = _vote(db, tenant, org, first.id)
        assert run.state is RunState.COMPLETED and run.acted_at is not None
        assert first.status == "approved"
        db.commit()


def test_another_company_sees_neither_claim_nor_run(admin, company) -> None:
    tenant, org = company
    claim_id = _submitted(admin, tenant, org)
    with _session(admin, tenant) as db:
        shown = _shown(db, tenant, claim_id)
    with _session(admin, uuid.uuid4()) as db:
        assert db.get(ExpenseClaim, claim_id) is None
        with pytest.raises(RunNotFound):
            _vote(db, tenant, org, claim_id, shown)


@pytest.mark.parametrize("first_is_vote", [True, False])
def test_a_vote_and_a_withdrawal_cannot_block_each_other(
    admin, company, first_is_vote: bool
) -> None:
    """Both lock the run first. The second waits for the first and is then
    refused; neither deadlocks and nothing half-saves."""
    tenant, org = company
    claim_id = _submitted(admin, tenant, org)
    first, second = (_vote, _cancel) if first_is_vote else (_cancel, _vote)
    failures: list[BaseException] = []

    def later() -> None:
        with _session(admin, tenant) as db:
            db.execute(text("SET LOCAL lock_timeout = '20s'"))
            try:
                second(db, tenant, org, claim_id)
                db.commit()
            except BaseException as error:
                failures.append(error)

    with _session(admin, tenant) as db:
        first(db, tenant, org, claim_id)
        thread = threading.Thread(target=later)
        thread.start()
        thread.join(timeout=1.0)
        assert thread.is_alive(), "the second command did not wait for the first"
        db.commit()
    thread.join(timeout=30)
    assert not thread.is_alive()

    assert len(failures) == 1, failures
    assert "deadlock" not in str(failures[0]).lower()
    assert "lock timeout" not in str(failures[0]).lower()
    with _session(admin, tenant) as db:
        claim = db.get(ExpenseClaim, claim_id)
        run = get_run(db, tenant_id=tenant, run_id=claim.approval_run_id)
        expected = (
            ("approved", RunState.COMPLETED)
            if first_is_vote
            else ("cancelled", RunState.CANCELLED)
        )
        assert (claim.status, run.state) == expected


@pytest.mark.parametrize("command", [_vote, _cancel])
def test_the_run_is_locked_before_the_claim(admin, company, command) -> None:
    """While a command waits for the run, it holds no lock on the claim. Taking
    them the other way round somewhere is how two commands deadlock."""
    tenant, org = company
    claim_id = _submitted(admin, tenant, org)
    failures: list[BaseException] = []

    def waiting() -> None:
        with _session(admin, tenant) as db:
            db.execute(text("SET LOCAL lock_timeout = '20s'"))
            try:
                command(db, tenant, org, claim_id)
                db.commit()
            except BaseException as error:  # reported below
                failures.append(error)

    with admin.connect() as holder:
        holder.execute(
            text(
                "SELECT r.id FROM mod_approvals.process_runs r JOIN "
                "mod_expenses.expense_claims c ON c.approval_run_id = r.id "
                "WHERE c.id = :c FOR UPDATE OF r"
            ),
            {"c": claim_id},
        )
        thread = threading.Thread(target=waiting)
        thread.start()
        thread.join(timeout=1.0)
        assert thread.is_alive(), "the command did not wait for the run"
        try:
            with admin.begin() as probe:
                probe.execute(
                    text(
                        "SELECT id FROM mod_expenses.expense_claims "
                        "WHERE id = :c FOR UPDATE NOWAIT"
                    ),
                    {"c": claim_id},
                )
        finally:
            holder.rollback()
            thread.join(timeout=30)
    assert not thread.is_alive() and not failures, failures


def test_a_receipt_and_a_locked_claim_cannot_deadlock(admin, company) -> None:
    """A vote holds the claim and then needs its lines. Attaching a receipt must
    queue behind it on the claim, holding no line."""
    tenant, org = company
    with _session(admin, tenant) as db:
        claim = _claim(db, tenant, org)
        claim_id, line_id = claim.id, claim.lines[0].id
        db.commit()
    failures: list[BaseException] = []

    def attach() -> None:
        with _session(admin, tenant) as db:
            db.execute(text("SET LOCAL lock_timeout = '20s'"))
            try:
                attach_stored_receipt(
                    db,
                    scope=TenantScope(tenant),
                    command=AttachStoredReceipt(line_id, uuid.uuid4()),
                    actor_party_id=org.claimant,
                    actor_reference="person:ada",
                    recorded_at=NOW,
                )
            except BaseException as error:
                failures.append(error)

    with _session(admin, tenant) as db:
        db.execute(
            text("SELECT 1 FROM mod_expenses.expense_claims WHERE id = :i FOR UPDATE"),
            {"i": claim_id},
        )
        thread = threading.Thread(target=attach)
        thread.start()
        thread.join(timeout=1.0)
        assert thread.is_alive(), "the receipt did not wait for the claim"
        db.execute(text("SET LOCAL lock_timeout = '5s'"))
        db.execute(
            text(
                "SELECT 1 FROM mod_expenses.expense_claim_lines "
                "WHERE id = :i FOR UPDATE"
            ),
            {"i": line_id},
        )
        db.commit()
    thread.join(timeout=30)
    assert not thread.is_alive()
    assert "deadlock" not in str(failures).lower()


def test_a_kept_one_step_process_gets_a_secondary_approver(admin, company) -> None:
    """`ex_0013`: the next version asks two where one approval was kept, the
    old version stays for what is under way, and a second run changes nothing."""
    tenant, _ = company
    step = {
        "kind": "approval",
        "label": "Finance",
        "who": [{"kind": "role", "ref": "finance"}],
        "how_many": 1,
        "due_in_days": None,
    }
    kept = {
        "paths": [],
        "otherwise": [step],
        "otherwise_no_approval": False,
    }
    with admin.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO mod_approvals.process_definitions (id, tenant_id, "
                "process_code, version, document, created_by, published_at) VALUES "
                "(:id, :tenant, 'expense.claim', 1, :document, :by, now())"
            ),
            {
                "id": uuid.uuid4(),
                "tenant": tenant,
                "document": json.dumps(kept),
                "by": uuid.uuid4(),
            },
        )
        for _ in range(2):
            for statement in second_approver.statements(
                ("expense.claim", "expense.advance"), step="ex_0013_secondary_step"
            ):
                connection.exec_driver_sql(statement)
        said = connection.execute(
            text(
                "SELECT actor_type FROM audit_events WHERE tenant_id = :tenant "
                "AND action = 'approvals.definition_published'"
            ),
            {"tenant": tenant},
        ).all()
        rows = connection.execute(
            text(
                "SELECT version, document FROM mod_approvals.process_definitions "
                "WHERE tenant_id = :tenant ORDER BY version"
            ),
            {"tenant": tenant},
        ).all()

    assert [row.version for row in rows] == [1, 2]
    assert [row.actor_type for row in said] == ["system"]
    assert rows[0].document == kept
    added = definition_from_document(rows[1].document, CLAIM_PROCESS)
    check_shape(added, CLAIM_PROCESS)
    (path,) = added.paths
    assert [c.fact for c in path.when] == ["needs_secondary"]
    assert [s.label for s in path.steps] == [
        "Finance",
        "Secondary approver was added, check who it is",
    ]
    assert [(w.kind, w.ref) for w in path.steps[1].who] == [("role", "finance")]
    assert [s.label for s in added.otherwise] == ["Finance"]
