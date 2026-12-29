"""Structural canaries for ``dotmac-approvals`` (ADR-0026).

These guard the boundary rather than the behaviour: the module decides approval
state and nothing else, on two declared planes, without inheriting the domain
vocabulary the audit ruled out. Three of them exist specifically because the
first draft of ADR-0026 got the rule wrong and review corrected it — a
correction with no gate behind it is a sentence that regresses.
"""

from __future__ import annotations

import ast
import importlib.util
import inspect
import tomllib
from pathlib import Path

import pytest
from dotmac_approvals import contracts, models, policy, service
from dotmac_approvals.manifest import module
from dotmac_kernel.namespaces import APPROVALS_MIGRATION_OWNER, MIGRATION_OWNER_LEDGER
from dotmac_kernel.planes import ModulePlane

MODULE_ROOT = Path(inspect.getfile(service)).parent
MIGRATION = MODULE_ROOT / "migrations/versions/ap_0001_approvals.py"
RELAY_MIGRATION = MODULE_ROOT / "migrations/versions/ap_0002_outbox_relay.py"
WITHDRAWAL_MIGRATION = MODULE_ROOT / "migrations/versions/ap_0003_withdrawals.py"
PIN_MIGRATION = MODULE_ROOT / "migrations/versions/ap_0004_definer_pg_temp.py"
REPO_ROOT = Path(__file__).resolve().parents[2]


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _imported_names(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def _called_attributes(path: Path) -> set[str]:
    calls: set[str] = set()
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            calls.add(node.func.attr)
    return calls


# ── The allocation ──────────────────────────────────────────────────────────


def test_manifest_matches_the_immutable_namespace_allocation() -> None:
    assert APPROVALS_MIGRATION_OWNER in MIGRATION_OWNER_LEDGER
    assert module.code == "approvals"
    assert module.short_code == "approvals"
    assert module.migration_prefix == "ap"
    assert module.migration_branch == "approvals"
    assert module.db_schema == "mod_approvals"
    assert module.core is False


def test_both_planes_are_declared_and_disjoint() -> None:
    """ADR-0023: a plane is DECLARED, never inferred from a missing column.

    Both tuples are populated because both planes exist in production today —
    ERP for tenant subjects, the vendor control plane for fleet plans.
    """
    assert tuple(module.tables) == (
        "approval_policies",
        "approval_requests",
        "approval_decisions",
        "approval_withdrawals",
        "approval_delegations",
        "process_settings",
        "process_definitions",
        "process_runs",
        "process_run_steps",
        "authority_limits",
    )
    assert tuple(module.platform_tables) == (
        "platform_approval_policies",
        "platform_approval_requests",
        "platform_approval_decisions",
        "platform_approval_withdrawals",
    )
    assert not set(module.tables) & set(module.platform_tables)


def test_withdrawal_evidence_is_append_only_on_both_planes() -> None:
    source = WITHDRAWAL_MIGRATION.read_text(encoding="utf-8")
    assert "selected_module_planes(MODULE_CODE)" in source
    assert "FORCE ROW LEVEL SECURITY" in source
    assert (
        "REVOKE ALL ON mod_approvals.platform_approval_withdrawals FROM app_user"
        in source
    )
    assert "BEFORE UPDATE OR DELETE" in source
    assert "refuse_withdrawal_mutation" in source
    assert source.count("effective_at >= approved_at") == 2
    assert 'ondelete="CASCADE"' not in source
    assert module.database_catalog is not None
    assert module.database_catalog.lineage_head == "ap_0009_put_aside"


def test_ap_0004_is_a_pin_only_revision_with_no_new_kernel_binding() -> None:
    """The revision changes function settings and nothing else: no body
    rewrite, no grant, no ownership change, no kernel import beyond the plane
    selection `ap_0003` already uses, and a revision id that fits the column."""
    source = PIN_MIGRATION.read_text(encoding="utf-8")
    tree = _tree(PIN_MIGRATION)
    assigned = {
        target.id: node.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    revision = ast.literal_eval(assigned["revision"])
    assert revision == "ap_0004_definer_pg_temp"
    assert len(revision) <= 32
    assert ast.literal_eval(assigned["down_revision"]) == "ap_0003_withdrawals"
    for name in ("COMMON_REQUIRES", "TENANT_REQUIRES", "PLATFORM_REQUIRES"):
        assert f"{name}: tuple[str, ...] = ()" in source
    kernel_imports = {
        name for name in _imported_names(PIN_MIGRATION) if name.startswith("dotmac")
    }
    assert kernel_imports == {"dotmac_kernel.planes"}
    assert "SET search_path = pg_catalog, pg_temp" in source
    assert "'pg_catalog, pg_temp'" not in source
    for forbidden in (
        "CREATE FUNCTION",
        "CREATE OR REPLACE",
        "OWNER TO",
        "GRANT ",
        "REVOKE ",
        "IF EXISTS",
    ):
        assert forbidden not in source, forbidden


def test_withdrawal_sql_identifiers_come_only_from_literal_plane_choices() -> None:
    """Machine-check the premise of the migration's narrow S608 exemption."""
    calls = [
        node
        for node in ast.walk(_tree(WITHDRAWAL_MIGRATION))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_install_withdrawal_guards"
    ]
    assert len(calls) == 2
    assert {call.keywords[0].value.value for call in calls} == {True, False}
    assert all(
        len(call.keywords) == 1
        and call.keywords[0].arg == "tenant"
        and isinstance(call.keywords[0].value, ast.Constant)
        for call in calls
    )


def test_withdrawal_downgrade_touches_only_the_selected_plane() -> None:
    spec = importlib.util.spec_from_file_location(
        "approvals_ap_0003_probe", WITHDRAWAL_MIGRATION
    )
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    class Recorder:
        def __init__(self) -> None:
            self.actions: list[str] = []

        def execute(self, statement: object) -> Recorder:
            self.actions.append(str(statement))
            return self

        def get_bind(self) -> Recorder:
            return self

        def scalar_one(self) -> bool:
            return False

        def drop_table(self, name: str, *, schema: str) -> None:
            assert schema == "mod_approvals"
            self.actions.append(f"DROP TABLE {name}")

    for selection, present, absent in (
        (ModulePlane.TENANT, "approval_withdrawals", "platform_approval_withdrawals"),
        (ModulePlane.PLATFORM, "platform_approval_withdrawals", "approval_withdrawals"),
    ):
        recorder = Recorder()
        migration.op = recorder
        migration.selected_module_planes = lambda _code, plane=selection: (plane,)
        migration.downgrade()
        assert f"DROP TABLE {present}" in recorder.actions
        assert f"DROP TABLE {absent}" not in recorder.actions
        assert all("IF EXISTS" not in action for action in recorder.actions)


def test_the_migration_declares_the_same_prerequisites_as_the_manifest() -> None:
    """Migration and manifest drifting apart is how an assembly discovers a
    missing prerequisite at deploy time instead of at compose time."""
    source = MIGRATION.read_text(encoding="utf-8")
    assert 'COMMON_REQUIRES = ("module_database_roles.v1",)' in source
    assert 'TENANT_REQUIRES = ("tenant_scope_catalog.v1",)' in source
    assert "PLATFORM_REQUIRES: tuple[str, ...] = ()" in source

    # The lineage now has TWO heads with an opinion, and the manifest is the
    # union of what they verify. `ap_0002` verifies `outbox_relay.v1` alone —
    # re-verifying `ap_0001`'s effects would give two revisions an opinion
    # about one effect — so this asserts the union rather than one file's tuple.
    relay = RELAY_MIGRATION.read_text(encoding="utf-8")
    assert 'COMMON_REQUIRES = ("outbox_relay.v1",)' in relay
    assert set(module.requires) == {"module_database_roles.v1", "outbox_relay.v1"}
    # `ap_0005` starts writing the tenant audit trail.
    delegations = (
        MODULE_ROOT / "migrations/versions/ap_0005_delegations.py"
    ).read_text(encoding="utf-8")
    assert (
        'TENANT_REQUIRES = ("tenant_audit_log.v1", "tenant_settings.v1")' in delegations
    )
    assert set(module.tenant_requires) == {
        "tenant_scope_catalog.v1",
        "tenant_audit_log.v1",
        "tenant_settings.v1",
    }
    assert set(module.platform_requires) == set()


def test_the_migration_uses_explicit_plane_intent_not_binding_availability() -> None:
    """A truthful tenant binding exists in Vendor CP, so `is_bound`/`all_bound`
    would recreate #159's bug by turning availability into installation intent."""
    source = MIGRATION.read_text(encoding="utf-8")
    assert "selected_module_planes(MODULE_CODE)" in source
    assert "all_bound" not in source
    assert "if ModulePlane.TENANT in planes:" in source
    assert "if ModulePlane.PLATFORM in planes:" in source


def test_the_module_requires_no_identity_or_rbac_estate() -> None:
    """ERP's service joined PersonRole/Role directly. Taking role membership as
    a value on `Actor` is what makes this module installable beside a product
    whose RBAC the kernel has never seen — so a prerequisite naming an identity
    catalogue would be a regression, not an addition."""
    assert all(
        "identity" not in requirement and "rbac" not in requirement
        for requirement in (
            *module.requires,
            *module.tenant_requires,
            *module.platform_requires,
        )
    )


# ── Planes stay apart ───────────────────────────────────────────────────────


def test_no_foreign_key_crosses_the_planes_or_leaves_the_module() -> None:
    """A subject id is a REFERENCE, not a relation. A module that could join to
    a product's tables would be a second reader of another owner's data and
    un-installable beside a product that spells them differently."""
    tenant_tables = {
        models.ApprovalPolicy.__table__,
        models.ApprovalRequest.__table__,
        models.ApprovalDecision.__table__,
        models.ApprovalDelegation.__table__,
        models.ProcessSetting.__table__,
        models.ProcessDefinition.__table__,
        models.ProcessRun.__table__,
        models.ProcessRunStep.__table__,
    }
    platform_tables = {
        models.PlatformApprovalPolicy.__table__,
        models.PlatformApprovalRequest.__table__,
        models.PlatformApprovalDecision.__table__,
    }
    platform_names = {table.name for table in platform_tables}
    tenant_names = {table.name for table in tenant_tables}

    for table in tenant_tables | platform_tables:
        for key in table.foreign_keys:
            target = key.column.table
            allowed_schema = target.schema in (None, "public", "mod_approvals")
            assert allowed_schema, f"{table.name} points outside the module: {target}"
            if target.schema != "mod_approvals":
                # The kernel maps `tenants` with schema=None, so identify the
                # host reference by NAME rather than by schema — checking the
                # schema alone would let a future FK to any unqualified host
                # table pass as "the tenant scope".
                assert target.name == "tenants", (
                    f"{table.name} references host table {target.name}; the only "
                    "permitted host reference is the tenant scope"
                )
                assert (
                    table in tenant_tables
                ), f"platform table {table.name} references the tenant scope"
                continue
            if table in platform_tables:
                assert target.name in platform_names, (
                    f"platform table {table.name} references {target.name} — no "
                    "foreign key may cross the planes"
                )
            else:
                assert target.name in tenant_names, (
                    f"tenant table {table.name} references {target.name} — no "
                    "foreign key may cross the planes"
                )


def test_platform_tables_carry_no_tenant_column() -> None:
    for model in (
        models.PlatformApprovalPolicy,
        models.PlatformApprovalRequest,
        models.PlatformApprovalDecision,
    ):
        assert "tenant_id" not in model.__table__.c, model.__tablename__


def test_every_tenant_table_has_a_not_null_tenant_and_composite_identity() -> None:
    for model in (
        models.ApprovalPolicy,
        models.ApprovalRequest,
        models.ApprovalDecision,
        models.ApprovalDelegation,
        models.ProcessSetting,
        models.ProcessDefinition,
        models.ProcessRun,
        models.ProcessRunStep,
    ):
        column = model.__table__.c["tenant_id"]
        assert not column.nullable, model.__tablename__


def test_a_duplicate_vote_is_refused_by_a_constraint_on_both_planes() -> None:
    """Quorum counts distinct people. In memory that is a check; durably it must
    be a constraint, or two racing approvals both pass."""
    for model, expected in (
        (models.ApprovalDecision, {"tenant_id", "request_id", "level", "actor_id"}),
        (models.PlatformApprovalDecision, {"request_id", "level", "actor_id"}),
    ):
        columns = {
            frozenset(constraint.columns.keys())
            for constraint in model.__table__.constraints
            if constraint.__class__.__name__ == "UniqueConstraint"
        }
        assert frozenset(expected) in columns, model.__tablename__


# ── The rules stay pure, the services stay thin ─────────────────────────────


def test_the_policy_engine_imports_no_persistence() -> None:
    """ADR-0026 § 5: shared pure policy code imports no persistence. It is what
    lets two separately named plane surfaces reach one verdict."""
    imported = _imported_names(Path(inspect.getfile(policy)))
    for forbidden in ("sqlalchemy", "dotmac_approvals.models", "dotmac_kernel.db"):
        assert not any(name.startswith(forbidden) for name in imported), imported


def test_services_never_commit_roll_back_or_build_a_session() -> None:
    """Hard rule 8, and a deliberate correction of the source: ERP's service
    called `db.commit()` in four places, which stops a caller composing an
    approval atomically with its own state change."""
    for name in ("service.py", "processes.py", "delegations.py", "limits.py"):
        called = _called_attributes(MODULE_ROOT / name)
        assert "commit" not in called, name
        assert "rollback" not in called, name
        assert "close" not in called, name
        assert "sessionmaker" not in called, name


def test_the_module_imports_no_consuming_domain() -> None:
    for source in MODULE_ROOT.rglob("*.py"):
        for name in _imported_names(source):
            assert not name.startswith("app"), f"{source.name} imports {name}"
            assert "erp" not in name and "vendor_cp" not in name, source.name


def test_the_outbox_adapter_is_the_only_file_touching_kernel_messaging() -> None:
    """The outbox owner imports kernel messaging only at the delivery seam."""
    for source in MODULE_ROOT.rglob("*.py"):
        if source.name == "outbox.py":
            continue
        assert not any(
            "messaging" in name for name in _imported_names(source)
        ), source.name


def test_withdrawal_has_no_public_state_only_bypass() -> None:
    """The public withdrawal command always pairs mutation with delivery."""
    import dotmac_approvals
    from dotmac_approvals import outbox

    for name in ("withdraw_tenant_approval", "withdraw_platform_approval"):
        assert name not in service.__all__
        assert not hasattr(service, name)
        assert getattr(dotmac_approvals, name) is getattr(outbox, name)
        assert name in outbox.__all__
    source = Path(inspect.getfile(outbox)).read_text(encoding="utf-8")
    assert "with conflict_savepoint(db):" in source
    assert (
        "emit_tenant_events(db, tenant_id=tenant_id, events=outcome.events)" in source
    )
    assert "emit_platform_events(db, events=outcome.events)" in source


def test_importing_the_package_never_builds_a_database_engine() -> None:
    """Import-safety is an invariant, not a preference.

    A manifest is imported by tooling, gates and test collection long before any
    database exists. `dotmac_kernel.messaging` re-exports through a chain that
    reaches `dotmac_kernel.db`, which builds an Engine from settings AT IMPORT
    TIME — so a module-level import of it would make this package unimportable
    wherever `DATABASE_URL` is unset, and would drag an engine into a process
    that only wanted to read the contracts.

    Caught by importing the package with no database configured, which is
    exactly the condition this asserts. The adapter therefore imports the kernel
    inside its two functions, and this is the check that keeps it there.
    """
    engine_building = ("dotmac_kernel.db", "dotmac_kernel.messaging")
    for source in MODULE_ROOT.rglob("*.py"):
        top_level: set[str] = set()
        for node in _tree(source).body:
            if isinstance(node, ast.Import):
                top_level.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_level.add(node.module)
        for name in top_level:
            assert not name.startswith(engine_building), (
                f"{source.name} imports {name} at module level; move it inside "
                "the function that needs it or the package stops being "
                "importable without a database"
            )


# ── The two review corrections, kept from regressing ────────────────────────


#: The two files that may name the kernel's `Money`: a typed amount fact compared
#: with a limit in the same currency (ADR-0081, amending ADR-0026 § 7a).
_AMOUNT_FILES = {"conditions.py", "authority.py"}
#: And the one that may add them: a period's authority limit is a total.
_ADDING_FILE = "authority.py"


def _money_violations(name: str, source: str) -> list[str]:
    """What a module file names that routing by amount does not permit."""
    tree = ast.parse(source)
    amounts = name in _AMOUNT_FILES
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            symbols = {alias.name for alias in node.names}
            if "money" in node.module.lower() and not (
                amounts
                and node.module == "dotmac_kernel.money"
                # A listed currency by its code, so that nobody types its decimals
                # (approved 26 December; to be reviewed in phase 13).
                and symbols <= {"Money", "Currency", "registered_currency"}
            ):
                found.append(f"imports {sorted(symbols)} from {node.module}")
        elif isinstance(node, ast.Import):
            found += [
                f"imports {alias.name}"
                for alias in node.names
                if "money" in alias.name.lower()
            ]
    identifiers = {
        node.id.lower() for node in ast.walk(tree) if isinstance(node, ast.Name)
    } | {
        node.attr.lower() for node in ast.walk(tree) if isinstance(node, ast.Attribute)
    }
    banned = {"money", "currency", "exchange_rate", "fx", "threshold_amount"}
    if amounts:
        banned -= {"money", "currency"}
        # Comparing only: no conversion and no arithmetic on amounts.
        banned |= {"convert", "multiply", "allocate", "add", "subtract", "sum"}
        arithmetic: tuple[type[ast.AST], ...] = (
            ast.Sub,
            ast.Mult,
            ast.Div,
            ast.FloorDiv,
            ast.Mod,
            ast.Pow,
        )
        if name != _ADDING_FILE:
            arithmetic = (ast.Add, *arithmetic)
        found += [
            f"does arithmetic on line {node.lineno}"
            for node in ast.walk(tree)
            if isinstance(node, ast.BinOp | ast.AugAssign | ast.UnaryOp)
            and isinstance(node.op, (*arithmetic, ast.USub))
        ]
    found += [f"names {token!r}" for token in sorted(banned & identifiers)]
    if "decimal" in source.lower() and name != "__init__.py":
        found.append("mentions decimal")
    return found


def test_the_module_holds_no_money_currency_or_fx_vocabulary() -> None:
    """ADR-0026 § 7a, as amended by ADR-0081: a process may compare a
    caller-supplied typed amount with a limit; conversion, rates, arithmetic and
    ledger logic stay with the domain.

    This is a RATCHET, not decoration. The audit's first recommendation was to
    port ERP's threshold selection with an FX rate and a conversion date inside
    a neutral-sounding module — one schema change from owning pricing.
    """
    for source in MODULE_ROOT.rglob("*.py"):
        text = source.read_text(encoding="utf-8")
        assert not _money_violations(source.name, text), source.name


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("processes.py", "from dotmac_kernel.money import Money\n"),
        ("processes.py", "limit.currency\n"),
        ("conditions.py", "from dotmac_kernel.money import ExchangeRate\n"),
        ("conditions.py", "rate.convert(amount)\n"),
        ("conditions.py", "fx = 1\n"),
        ("conditions.py", "over = amount - limit\n"),
        ("conditions.py", "total += amount\n"),
        ("authority.py", "over = amount - limit\n"),
        ("authority.py", "share = amount * rate\n"),
        ("limits.py", "from dotmac_kernel.money import Money\n"),
    ],
)
def test_the_amount_exemption_is_no_wider_than_the_typed_fact(
    name: str, source: str
) -> None:
    assert _money_violations(name, source)


def test_policy_codes_are_data_and_subject_types_are_opaque_strings() -> None:
    """ADR-0026 § 4. An operator invents a policy code at runtime; only CODE
    introduces a subject type, and that declaration lives on the CONSUMING
    module's manifest, never here.

    So this package must ship no enum of either. The first draft of the ADR
    turned "policy kinds" into manifest-declared "policy codes", which would
    have put a software release between an operator and their own configuration.
    """
    enum_names = {
        node.name
        for node in ast.walk(_tree(Path(inspect.getfile(contracts))))
        if isinstance(node, ast.ClassDef)
        and any(
            isinstance(base, ast.Name) and base.id.endswith("Enum")
            for base in node.bases
        )
    }
    assert enum_names == {
        "ApprovalState",
        "DecisionAction",
        "ApproverKind",
        "SoDRule",
        # Wave 2. What a specific ACTOR may do to a specific request, derived by
        # this module from the policy revision and the decisions already
        # recorded. Not a policy code and not a subject type: it names no
        # configuration an operator invents and no document class a consuming
        # module declares, which are the two things the premise above forbids.
        "RequestAction",
        # 0.1.0a8. Why a hold refused to vouch for a request: a closed set of
        # failed PREMISES (malformed digest, not found, subject, digest,
        # withdrawn, not approved, no approve decision), fixed by this module's
        # own logic. Not a policy code and not a subject type, for the same
        # reason as RequestAction above.
        "ApprovalHoldRefusal",
    }, enum_names
    assert models.ApprovalPolicy.__table__.c["policy_code"].type.python_type is str
    assert models.ApprovalRequest.__table__.c["subject_type"].type.python_type is str


def test_the_public_api_names_its_plane_and_carries_no_plane_flag() -> None:
    """ADR-0026 § 5: no `platform=` argument, no nullable tenant. A caller states
    its security context by naming the operation."""
    tenant_functions = [
        service.publish_tenant_policy_version,
        service.request_tenant_approval,
        service.record_tenant_decision,
        service.evaluate_tenant_approval,
        service.cancel_tenant_request,
    ]
    platform_functions = [
        service.publish_platform_policy_version,
        service.request_platform_approval,
        service.record_platform_decision,
        service.evaluate_platform_approval,
        service.cancel_platform_request,
    ]
    for function in tenant_functions:
        parameters = inspect.signature(function).parameters
        assert "tenant_id" in parameters, function.__name__
    for function in platform_functions:
        parameters = inspect.signature(function).parameters
        assert "tenant_id" not in parameters, function.__name__
    for function in tenant_functions + platform_functions:
        parameters = set(inspect.signature(function).parameters)
        assert not parameters & {"platform", "is_platform", "plane", "scope"}


# ── Release posture ─────────────────────────────────────────────────────────


def test_the_package_exposes_the_manifest_attribute_the_allowlist_names() -> None:
    """The release verifier resolves `<import_name>.<manifest_attr>` on the
    INSTALLED wheel, so the package root must actually export it.

    This is the check the release job made for me the hard way: the first
    dispatch of `dotmac-approvals 0.1.0a1` failed at "Release wheel smoke" with
    `module 'dotmac_approvals' has no attribute 'module'`, because `__init__`
    re-exported the contracts and not the manifest. Nothing published — the
    build fails closed before publish — but the feedback arrived a merge and a
    dispatch later than it needed to.

    Asserted against the ALLOWLIST rather than a literal, so the two cannot
    drift: renaming the attribute in one place now fails here.
    """
    import json

    import dotmac_approvals

    entry = json.loads(
        (REPO_ROOT / ".github/release-modules.json").read_text(encoding="utf-8")
    )["modules"]["dotmac-approvals"]
    attribute = entry["manifest_attr"]
    assert hasattr(dotmac_approvals, attribute), (
        f"the allowlist resolves dotmac_approvals.{attribute} on the installed "
        f"wheel, but the package root does not export {attribute!r}"
    )
    assert getattr(dotmac_approvals, attribute) is module
    assert attribute in dotmac_approvals.__all__


def test_the_release_entry_matches_the_allocation_it_publishes() -> None:
    """The entry landed WITH the live Postgres proof, not ahead of it.

    Absence from the closed allowlist was the safety mechanism while
    `tests/test_approvals_isolation.py` had not run against a real database
    (ADR-0026 § 8). It has now, in the same change, so the entry exists — and
    what it asserts has to match the allocation, or a release would publish a
    wheel claiming a schema and a kernel floor the module does not have.
    """
    import json

    allowlist = json.loads(
        (REPO_ROOT / ".github/release-modules.json").read_text(encoding="utf-8")
    )["modules"]
    entry = allowlist["dotmac-approvals"]
    assert entry["db_schema"] == module.db_schema
    assert entry["import_name"] == "dotmac_approvals"
    assert entry["tag_prefix"] == "dotmac-approvals-v"
    assert entry["kernel_floor"] == "0.1.0a113"
    # The lineage is a REQUIRED wheel content: this repository does not compose
    # the module, so a wheel that shipped the manifest and dropped the migration
    # would fail first in an adopter's deployment rather than here.
    assert (
        "dotmac_approvals/migrations/versions/ap_0001_approvals.py"
        in entry["wheel_contents"]["required"]
    )
    # Only dotmac-ticketing may import Alembic at runtime; this module emits no
    # DDL into a consumer's migration.
    assert "alembic" not in entry["wheel_contents"]["allowed_requires"]


def test_the_dossier_records_the_production_adopter() -> None:
    dossier = tomllib.loads(
        (REPO_ROOT / "packages/dotmac-approvals/EXTRACTION.toml").read_text(
            encoding="utf-8"
        )
    )
    assert dossier["status"] == "adopted"
    assert dossier["contract_consumers"] == ["dotmac_vendor_control_plane"]
    assert dossier["candidate_consumers"] == ["dotmac_erp", "dotmac_sub"]
    # AdoptionEvidenceV1. The migration citation moved AND was corrected in the
    # move: the old string said `v013_approvals_authority`, and no revision with
    # that id exists — the real one carries a `_switch` suffix. Free text could
    # not tell the difference.
    rows = dossier["adoption_evidence"]
    by_kind = {r["kind"]: r for r in rows}  # type: ignore[union-attr]
    assert set(by_kind) == {
        "pinned_at",
        "deploy_run",
        "image_digest",
        "live_observation",
    }
    assert all(
        r["repository"] == "dotmac_vendor_control_plane"
        and r["commit"] == "f8f8c3fd636e663e4a17275c19e82fc1667aa52a"
        for r in rows  # type: ignore[union-attr]
    )
    assert by_kind["deploy_run"]["run_id"] == "32022599873"
    assert by_kind["pinned_at"]["expected"] == "0.1.0a4"
    assert by_kind["live_observation"]["subject"] == "mod_approvals"
    assert "v013_approvals_authority_switch" in by_kind["live_observation"]["observed"]


def _for_update_calls(function_name: str) -> list[ast.Call]:
    """Every `.with_for_update(...)` call inside one top-level service function."""
    tree = _tree(Path(inspect.getfile(service)))
    function = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == function_name
    )
    return [
        node
        for node in ast.walk(function)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "with_for_update"
    ]


def _keyword(call: ast.Call, name: str) -> object:
    for keyword in call.keywords:
        if keyword.arg == name and isinstance(keyword.value, ast.Constant):
            return keyword.value.value
    return None


def test_the_hold_barrier_lock_modes_are_pinned() -> None:
    """The hold is only a barrier because of TWO lock modes together.

    `hold_platform_approval` takes the request row FOR SHARE (`read=True`), and
    `_withdraw_platform_approval` takes it FOR UPDATE (no `read`, no
    `key_share`). FOR UPDATE conflicts with every row lock, so a withdrawal waits
    for every holder. Weaken either side and the barrier silently dissolves:
    FOR NO KEY UPDATE on the withdrawal would not wait for a FOR KEY SHARE hold,
    and an exclusive hold would serialize concurrent dependent transitions. The
    PostgreSQL race tests cannot see every such weakening, so the modes are
    pinned here.
    """
    hold = _for_update_calls("hold_platform_approval")
    assert len(hold) == 1, hold
    assert _keyword(hold[0], "read") is True
    assert _keyword(hold[0], "key_share") in (None, False)

    withdraw = _for_update_calls("_withdraw_platform_approval")
    assert withdraw, "the platform withdrawal no longer locks its request row"
    request_lock = withdraw[0]
    assert _keyword(request_lock, "read") in (None, False)
    assert _keyword(request_lock, "key_share") in (None, False)


def _uses_approvals(tree: ast.Module) -> bool:
    """Whether the file imports approvals, in any spelling (static or by name)."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            names = [node.value]
        else:
            continue
        if any(n.split(".")[0] == "dotmac_approvals" for n in names):
            return True
    return False


def _made_up_shown(tree: ast.Module) -> list[int]:
    """Lines that build approvals' ``Shown`` or read it off a run. Only a file
    that imports approvals can hold its types; another module's field that
    happens to be called ``shown`` is not this."""
    if not _uses_approvals(tree):
        return []
    lines = []
    for node in ast.walk(tree):
        made = isinstance(node, ast.Call) and "Shown" in (
            getattr(node.func, "id", ""),
            getattr(node.func, "attr", ""),
        )
        read = isinstance(node, ast.Attribute) and node.attr == "shown"
        if made or read:
            lines.append(node.lineno)
    return lines


def test_no_module_makes_up_what_a_person_was_shown() -> None:
    """A vote carries the run and content the person saw. A module that built one
    itself, or read it off the current run, would approve unseen content."""
    offenders: list[str] = []
    for path in sorted((REPO_ROOT / "packages").glob("*/src/**/*.py")):
        if path.is_relative_to(MODULE_ROOT):
            continue
        offenders += [f"{path.name}:{line}" for line in _made_up_shown(_tree(path))]
    assert not offenders


@pytest.mark.parametrize(
    "planted",
    [
        "from dotmac_approvals import Shown\nShown(run, 1, digest)\n",
        "from dotmac_approvals import processes\nprocesses.vote(shown=run.shown)\n",
        "import dotmac_approvals.process_contracts as c\nc.Shown(run, 1, digest)\n",
    ],
)
def test_a_planted_made_up_shown_is_caught(planted: str) -> None:
    assert _made_up_shown(ast.parse(planted))


def test_another_modules_shown_field_is_not_approvals() -> None:
    other = "from dotmac_kernel.settings_pages import SettingsField\nfield.shown\n"
    assert not _made_up_shown(ast.parse(other))
