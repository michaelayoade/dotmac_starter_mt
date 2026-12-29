"""Structural guards for `dotmac-deployment-control`, each with a sensitivity proof.

The guard unique to this module is the one that keeps it from becoming a second
transport authority. Deployment control sits directly beside the Integrator, and
the temptation to bring "just one" provider helper across is the strongest in the
programme — an endpoint field, a retry policy, an HTTP client for a health check.

Every detector is exercised twice: once against the real package and once against
a synthetic violation (ADR-0018). Several scan AST identifiers rather than text,
because this module's prose names every piece of transport state precisely to
explain what it does not own.

Static only; no database.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import re
import tomllib
from pathlib import Path

import pytest
from dotmac_deployment_control import module
from dotmac_kernel.namespaces import (
    DEPLOYMENT_CONTROL_MIGRATION_OWNER,
    MIGRATION_OWNER_LEDGER,
    module_schema,
)

from tests.architecture import adoption_evidence as evidence_schema

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = REPO_ROOT / "packages/dotmac-deployment-control"
SRC = PACKAGE_ROOT / "src/dotmac_deployment_control"
MIGRATION = SRC / "migrations/versions/dc_0001_deployment_control.py"

#: The git blob id of each revision in `dotmac_deployment_control` at ad95f4e
#: (0.1.0a17), as `git ls-tree` prints it there. A released revision is history.
SOURCE_REVISION_BLOBS = {
    "dc_0001_deployment_control.py": ("4aabc4efb96df3b5f353f2c563cb3f644c87d742"),
    "dc_0002_canonical_plan_digest.py": ("e83701bb604be038d767b36240f5b7866e981adc"),
    "dc_0003_execution_plan_binding.py": ("699f9103f314cd87f30ea823929569f7eaec520f"),
    "dc_0004_authorized_image_set.py": ("7de122d0a71b9cf84501792a03611c48b6447405"),
    "dc_0005_portable_authorization.py": ("8bbd9a2715a0f17abfcbe8fd3de74b8d30362e02"),
    "dc_0006_observation_key_identity.py": ("7009d184831e00b09cbf141782d2bc29cc05e73c"),
    "dc_0007_signed_dispatch_envelope.py": ("7dbfa7a1d519c7967107cf042d7ab25d79077b91"),
    "dc_0008_recovery_grants.py": ("e13b98399849621902edf7b8d505180903b732d2"),
    "dc_0009_prestate_discriminator.py": ("85914d1998313fb98043891bc5b115354d9aa37c"),
    "dc_0010_attempt_settlements.py": ("29cf2ea06d2500302d4e5a94fd25fd1705007214"),
    "dc_0011_attestation_registry.py": ("7333d2a09a17402ee81def00c558c3d90d03603d"),
    "dc_0012_rehearsal_lifecycle.py": ("7c96a3915d5ce3497bd7a3a7442c9a4c406bf804"),
    "dc_0013_host_admission.py": ("9bb1f6a296b7fd85d3ecfd402acb1b46466308c4"),
    "dc_0014_rehearsal_issuer_ledger.py": ("2e037cde8146fb5ca7217eb00dbd1a10e2a37d97"),
    "dc_0015_plan_purpose.py": ("4c720e6835b4d9a1b5c9edb44261b00327cd5dd9"),
    "dc_0016_controller_key_nonreuse.py": ("5002958ea0fe54d4aa6ff82eb8001f61e221a4d9"),
}


def _blob_id(path: Path) -> str:
    data = path.read_bytes()
    return hashlib.sha1(
        b"blob %d\0" % len(data) + data, usedforsecurity=False
    ).hexdigest()


#: What `dc_0001` created, and which of it the online role may or may not change.
DC_0001_TABLES = (
    "deployment_targets",
    "target_credentials",
    "deployment_plans",
    "rollouts",
    "rollout_attempts",
    "observation_receipts",
    "observation_attempts",
)
EVIDENCE_TABLES = ("rollout_attempts", "observation_attempts", "observation_receipts")
MUTABLE_TABLES = (
    "deployment_targets",
    "target_credentials",
    "deployment_plans",
    "rollouts",
)

SIBLING_ROOTS = frozenset(
    {
        "dotmac_template_studio",
        "dotmac_ticketing",
        "dotmac_release_catalog",
        "dotmac_entitlement_allocation",
        "dotmac_commercial_agreements",
        "dotmac_licensing",
        "dotmac_application_directory",
        "dotmac_files",
        "dotmac_imports",
        "dotmac_integration",
        "dotmac_approvals",
        "dotmac_numbering",
        "dotmac_people",
        "dotmac_durable_timers",
        "dotmac_auth_oidc",
        "dotmac_campaigns",
        "dotmac_ui",
        "app",
        "vendor_cp",
    }
)

#: Anything that could perform, or describe how to perform, provider I/O.
TRANSPORT_ROOTS = frozenset(
    {
        "requests",
        "httpx",
        "urllib",
        "urllib3",
        "http",
        "socket",
        "ssl",
        "paramiko",
        "fabric",
        "kubernetes",
        "docker",
        "boto3",
        "aiohttp",
        "cryptography",
    }
)


def _sources() -> list[Path]:
    return sorted(SRC.rglob("*.py"))


def _imported_roots(source: str) -> set[str]:
    """Every top-level module name a source imports, from the AST."""
    roots: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def _identifiers(source: str) -> set[str]:
    """Every name a source DEFINES or READS. Deliberately not string contents:
    a docstring saying "transport stayed with the Integrator" is the opposite of
    a violation."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, ast.ClassDef | ast.FunctionDef):
            names.add(node.name)
        elif isinstance(node, ast.keyword) and node.arg:
            names.add(node.arg)
    return names


# ── Allocation parity ───────────────────────────────────────────────────────


class TestTheManifestMatchesTheLedger:
    def test_the_ledger_row_exists_and_is_registered(self) -> None:
        assert DEPLOYMENT_CONTROL_MIGRATION_OWNER in MIGRATION_OWNER_LEDGER

    def test_every_manifest_field_matches_its_ledger_row(self) -> None:
        owner = DEPLOYMENT_CONTROL_MIGRATION_OWNER
        assert module.code == owner.owner == "deployment_control"
        assert module.migration_prefix == owner.prefix == "dc"
        assert module.migration_branch == owner.branch_label == "deployment_control"
        assert module.db_schema == owner.db_schema == module_schema("deploy")

    def test_the_prefix_and_schema_are_unique_fleet_wide(self) -> None:
        prefixes = [owner.prefix for owner in MIGRATION_OWNER_LEDGER]
        schemas = [o.db_schema for o in MIGRATION_OWNER_LEDGER if o.db_schema]
        assert prefixes.count("dc") == 1
        assert schemas.count(module_schema("deploy")) == 1


class TestTheReleasedLineageIsUnchanged:
    def test_dc_0001_to_dc_0016_are_byte_for_byte_the_sources(self) -> None:
        found = {
            path.name: _blob_id(path)
            for path in MIGRATION.parent.glob("dc_*.py")
            if path.name < "dc_0017"
        }
        assert found == SOURCE_REVISION_BLOBS


class TestSecondStep:
    def test_every_action_that_needs_it_is_refused_without_it_by_default(
        self,
    ) -> None:
        """The list is the module's own, and no command assumes the step."""
        import dotmac_deployment_control as package

        assert set(package.SECOND_STEP_ACTIONS) >= {
            "deploy",
            "try_again",
            "go_back",
            "restore",
        }
        for name in (
            "StartDeploymentCommand",
            "AbandonCommand",
            "RegisterServerCommand",
            "ConfirmServerCommand",
            "RemoveServerCommand",
            "AssignServerCommand",
        ):
            fields = {f.name: f for f in dataclasses.fields(getattr(package, name))}
            assert fields["second_step_done"].default is False, name


class TestThePlaneIsDeclaredNotDiscovered:
    def test_the_tenant_plane_is_empty(self) -> None:
        """A module that decides what a FLEET should run cannot live inside one
        of the deployments it decides about."""
        assert module.tables == ()

    def test_every_platform_table_is_mapped_or_retired(self) -> None:
        from dotmac_deployment_control.models import (
            RETIRED_PLATFORM_TABLES,
            SCHEMA,
            Deployment,
            DeploymentStep,
            DeploymentTarget,
            Server,
            ServerEnrolment,
        )

        models = (
            DeploymentTarget,
            Server,
            ServerEnrolment,
            Deployment,
            DeploymentStep,
        )
        mapped = {m.__tablename__ for m in models}
        assert not mapped & set(RETIRED_PLATFORM_TABLES)
        assert mapped | set(RETIRED_PLATFORM_TABLES) == set(module.platform_tables)
        assert all(m.__table__.schema == SCHEMA for m in models)

    def test_no_model_carries_a_tenant_column(self) -> None:
        from dotmac_deployment_control import models as model_module

        for name in model_module.__all__:
            candidate = getattr(model_module, name)
            table = getattr(candidate, "__table__", None)
            if table is not None:
                assert "tenant_id" not in table.columns, name


# ── The guard unique to this module ─────────────────────────────────────────


class TestNoTransportCameAcross:
    """ADR-0024 / hard rule 28: the Integrator owns everything after the intent.

    This module sits directly beside it, and the temptation to bring one helper
    across is the strongest in the programme.
    """

    _TRANSPORT_NAMES = frozenset(
        {
            "endpoint",
            "endpoint_url",
            "base_url",
            "connection_ref",
            "credential_ref",
            "provider",
            "provider_code",
            "retry_policy",
            "retry_after",
            "backoff",
            "checkpoint",
            "webhook",
            "signature_header",
            "timeout_seconds",
        }
    )

    def test_the_package_imports_nothing_that_could_perform_provider_io(
        self,
    ) -> None:
        offenders: list[str] = []
        for path in _sources():
            for bad in sorted(_imported_roots(path.read_text()) & TRANSPORT_ROOTS):
                offenders.append(f"{path.relative_to(REPO_ROOT)} imports {bad}")
        assert not offenders, "\n".join(offenders)

    def test_the_distribution_declares_no_transport_dependency(self) -> None:
        data = tomllib.loads((PACKAGE_ROOT / "pyproject.toml").read_text())
        declared = set(data["tool"]["poetry"]["dependencies"])
        assert not (declared & TRANSPORT_ROOTS), declared & TRANSPORT_ROOTS

    def test_no_source_file_names_transport_state(self) -> None:
        offenders: list[str] = []
        for path in _sources():
            for bad in sorted(_identifiers(path.read_text()) & self._TRANSPORT_NAMES):
                offenders.append(f"{path.relative_to(REPO_ROOT)} names {bad}")
        assert not offenders, "\n".join(offenders)

    def test_the_order_carries_what_never_how(self) -> None:
        from dotmac_deployment_control import DeploymentOrderV1

        fields = set(DeploymentOrderV1.__dataclass_fields__)
        assert not (fields & self._TRANSPORT_NAMES), fields & self._TRANSPORT_NAMES
        assert {"order_number", "image", "environment", "not_after"} <= fields

    def test_no_migration_column_is_transport_shaped(self) -> None:
        for path in MIGRATION.parent.glob("dc_*.py"):
            columns = set(
                re.findall(r'sa\.Column\(\s*"([a-z_0-9]+)"', path.read_text())
            )
            assert not (columns & self._TRANSPORT_NAMES), (path.name, columns)

    def test_the_detectors_fire_against_synthetic_violations(self) -> None:
        """Sensitivity proof (ADR-0018), including the false positives they must
        NOT produce."""
        assert _imported_roots("import httpx") & TRANSPORT_ROOTS
        assert (
            not _imported_roots("from dotmac_kernel.audit import x") & TRANSPORT_ROOTS
        )
        assert _identifiers("row.endpoint_url = url") & self._TRANSPORT_NAMES
        assert _identifiers("def go(retry_policy): pass") & self._TRANSPORT_NAMES
        # Prose about what the module does not own is not a violation.
        assert not (
            _identifiers('"""The Integrator owns retry_policy and endpoint_url."""')
            & self._TRANSPORT_NAMES
        )
        assert not (
            _identifiers("order = DeploymentOrderV1(image=image)")
            & self._TRANSPORT_NAMES
        )


class TestItVerifiesNothingItself:
    """ADR-0007: signature and possession checking are the KERNEL's. A second
    verifier here could disagree with the first, and the disagreement would be
    invisible until it mattered."""

    _VERIFY_NAMES = frozenset(
        {"verify_signature", "check_signature", "ed25519", "sign", "signing_key"}
    )

    def test_no_source_file_implements_verification(self) -> None:
        offenders: list[str] = []
        for path in _sources():
            for bad in sorted(_identifiers(path.read_text()) & self._VERIFY_NAMES):
                offenders.append(f"{path.relative_to(REPO_ROOT)} names {bad}")
        assert not offenders, "\n".join(offenders)

    def test_the_proven_server_identity_arrives_as_a_value(self) -> None:
        """The caller runs the kernel verifier and passes the result in."""
        from dotmac_deployment_control import FinishReport, StepReport

        assert "server_id" in StepReport.__dataclass_fields__
        assert "server_id" in FinishReport.__dataclass_fields__

    def test_the_detector_fires_against_a_synthetic_violation(self) -> None:
        assert _identifiers("def verify_signature(x): pass") & self._VERIFY_NAMES
        assert not _identifiers("status = report.server_id") & self._VERIFY_NAMES


class TestNoHealthStatusIsHeld:
    """Ruling A4 keeps health separate from fleet, so "no mutating consumer of
    health" stays a checkable dependency direction. A health column here would
    make this module the thing everything else reads to decide what to do."""

    _HEALTH_NAMES = frozenset(
        {"health", "health_status", "healthy", "heartbeat", "last_seen_at", "uptime"}
    )

    def test_no_model_column_is_health_shaped(self) -> None:
        from dotmac_deployment_control import models as model_module

        offenders: list[str] = []
        for name in model_module.__all__:
            table = getattr(getattr(model_module, name), "__table__", None)
            if table is None:
                continue
            for column in table.columns:
                if column.name in self._HEALTH_NAMES:
                    offenders.append(f"{name}.{column.name}")
        assert not offenders, offenders

    def test_the_detector_fires_against_a_synthetic_violation(self) -> None:
        assert "health_status" in self._HEALTH_NAMES
        assert "last_observed_at" not in self._HEALTH_NAMES, (
            "an observation timestamp is provenance, not health — the guard must "
            "not flag the column the module legitimately owns"
        )


# ── Independence and transaction authority ──────────────────────────────────


class TestTheModuleImportsNoSibling:
    def test_no_source_file_imports_another_distribution(self) -> None:
        offenders: list[str] = []
        for path in _sources():
            for bad in sorted(_imported_roots(path.read_text()) & SIBLING_ROOTS):
                offenders.append(f"{path.relative_to(REPO_ROOT)} imports {bad}")
        assert not offenders, "\n".join(offenders)

    def test_the_detector_fires_against_a_synthetic_violation(self) -> None:
        assert (
            _imported_roots("from dotmac_licensing import get_issuance") & SIBLING_ROOTS
        )
        assert not _imported_roots("from dotmac_kernel.audit import x") & SIBLING_ROOTS


class TestTheModuleOwnsNoTransaction:
    _FORBIDDEN = re.compile(
        r"\b(?:db|session|self\._session)\.(?:commit|rollback)\s*\(|"
        r"\bsessionmaker\s*\(|\bSessionLocal\s*\(|\bPlatformSessionLocal\s*\(|"
        r"\bSession\s*\([^)]"
    )

    def test_no_source_file_commits_rolls_back_or_builds_a_session(self) -> None:
        offenders = [
            str(path.relative_to(REPO_ROOT))
            for path in _sources()
            if self._FORBIDDEN.search(path.read_text())
        ]
        assert not offenders, offenders

    def test_the_detector_fires_against_a_synthetic_violation(self) -> None:
        assert self._FORBIDDEN.search("    db.commit()")
        assert not self._FORBIDDEN.search("    session.flush()")


# ── The published vocabulary ────────────────────────────────────────────────


class TestThePublishedFactsMatchWhatIsEmitted:
    def test_every_emitted_event_type_is_published(self) -> None:
        from dotmac_deployment_control import PUBLISHED_EVENT_TYPES
        from dotmac_deployment_control import facts as facts_module

        emitted = {
            value
            for name, value in vars(facts_module).items()
            if name.isupper()
            and name.endswith("_V1")
            and name != "ORDER_SCHEMA_V1"
            and isinstance(value, str)
        }
        assert emitted == set(PUBLISHED_EVENT_TYPES)

    def test_every_published_type_is_referenced_by_the_service(self) -> None:
        from dotmac_deployment_control import PUBLISHED_EVENT_TYPES
        from dotmac_deployment_control import facts as facts_module

        service_source = (SRC / "service.py").read_text()
        by_value = {
            value: name
            for name, value in vars(facts_module).items()
            if isinstance(value, str) and value in PUBLISHED_EVENT_TYPES
        }
        unreferenced = [
            value
            for value in PUBLISHED_EVENT_TYPES
            if f"facts.{by_value[value]}" not in service_source
        ]
        assert not unreferenced, unreferenced

    def test_every_type_carries_an_explicit_version_suffix(self) -> None:
        from dotmac_deployment_control import PUBLISHED_EVENT_TYPES

        assert all(re.search(r"\.v\d+$", t) for t in PUBLISHED_EVENT_TYPES)


class TestTheAuditActionsAreDeclaredAndConsumed:
    def test_the_manifest_declares_exactly_what_the_service_writes(self) -> None:
        from dotmac_deployment_control import service

        names = (
            "AUDIT_ACTION_TARGET",
            "AUDIT_ACTION_SERVER",
            "AUDIT_ACTION_DEPLOYMENT",
        )
        assert set(module.audit_actions) == {getattr(service, n) for n in names}
        service_source = (SRC / "service.py").read_text()
        for name in names:
            assert f"action={name}" in service_source, name


# ── The migration ───────────────────────────────────────────────────────────


class TestTheMigrationStatesItsWholeAccessSurface:
    @pytest.fixture
    def sql(self) -> str:
        return MIGRATION.read_text()

    def test_every_table_is_revoked_from_the_tenant_app_role(self, sql: str) -> None:
        for table in DC_0001_TABLES:
            assert f'_revoke("{table}")' in sql, table

    def test_the_online_platform_role_can_reach_every_table(self, sql: str) -> None:
        """Declared-and-unusable is a violation too (hard rule 27)."""
        assert "GRANT USAGE ON SCHEMA mod_deploy TO platform_api" in sql
        for table in DC_0001_TABLES:
            assert re.search(
                rf'_grant\("[A-Z, ]*SELECT[A-Z, ]*", "{table}", "platform_api"\)', sql
            ), table

    def test_the_three_evidence_tables_grant_no_update_or_delete_to_any_role(
        self, sql: str
    ) -> None:
        for table in EVIDENCE_TABLES:
            for privileges, role in re.findall(
                rf'_grant\("([A-Z, ]+)", "{table}", "(\w+)"\)', sql
            ):
                assert "UPDATE" not in privileges, (table, role)
                assert "DELETE" not in privileges, (table, role)

    def test_the_four_mutable_tables_do_grant_update_to_the_online_role(
        self, sql: str
    ) -> None:
        """The other half: withholding UPDATE from a table whose lifecycle lives
        on it would make the module unusable while passing every test above."""
        for table in MUTABLE_TABLES:
            assert f'_grant("UPDATE", "{table}", "platform_api")' in sql or re.search(
                rf'_grant\("[A-Z, ]*UPDATE[A-Z, ]*", "{table}", "platform_api"\)', sql
            ), table

    def test_the_append_only_trigger_covers_all_three_evidence_tables(
        self, sql: str
    ) -> None:
        for table in EVIDENCE_TABLES:
            assert f"BEFORE UPDATE OR DELETE ON mod_deploy.{table}" in sql

    def test_the_claim_proof_checks_are_declared_in_the_migration(
        self, sql: str
    ) -> None:
        """Declared on the model AND here, deliberately: the unit lane builds its
        schema from the model metadata, so a constraint living only in the
        migration would mean the fast tests run against a schema production does
        not have."""
        assert "ck_observation_identity_needs_valid_signature" in sql
        assert "ck_observation_eligibility_needs_valid_signature" in sql

    def test_the_schema_is_a_literal_and_fully_qualified(self, sql: str) -> None:
        assert 'schema="mod_deploy"' in sql
        assert "search_path" not in sql

    def test_the_lineage_is_a_root_naming_its_own_branch(self, sql: str) -> None:
        assert 'revision = "dc_0001_deployment_control"' in sql
        assert "down_revision = None" in sql
        assert 'branch_labels = ("deployment_control",)' in sql
        assert len("dc_0001_deployment_control") <= 32

    def test_it_names_no_foreign_revision(self, sql: str) -> None:
        assert "depends_on = resolve_depends_on(COMMON_REQUIRES)" in sql
        assert not re.search(r'depends_on\s*=\s*[\'"]', sql)

    def test_it_verifies_both_prerequisites_before_any_ddl(self, sql: str) -> None:
        verify_at = sql.index("require_prerequisites(op.get_bind(), REQUIRES)")
        first_ddl = sql.index("CREATE SCHEMA IF NOT EXISTS mod_deploy")
        assert verify_at < first_ddl
        assert set(module.requires) == {
            "idempotency_ledger.v1",
            "platform_audit_log.v1",
        }

    def test_the_grant_sweep_fires_against_a_synthetic_violation(self) -> None:
        """Sensitivity proof (ADR-0018)."""
        leaky = '_grant("SELECT, DELETE", "observation_attempts", "app_admin")'
        found = re.findall(
            r'_grant\("([A-Z, ]+)", "observation_attempts", "(\w+)"\)', leaky
        )
        assert found and "DELETE" in found[0][0]


# ── The dossier ─────────────────────────────────────────────────────────────


class TestTheExtractionDossierIsHonestAboutSplitProvenance:
    @pytest.fixture
    def dossier(self) -> dict[str, object]:
        return tomllib.loads((PACKAGE_ROOT / "EXTRACTION.toml").read_text())

    def test_it_does_not_claim_product_first(self, dossier: dict[str, object]) -> None:
        """Rule 24's test is a qualifying PRODUCTION-USED implementation, and a
        never-merged, never-deployed branch is not one however good it is.
        Claiming `product-first` would borrow a stronger word than the
        provenance supports."""
        assert dossier["source_mode"] == "greenfield-after-inventory"

    def test_it_explains_why_the_reference_does_not_make_it_product_first(
        self, dossier: dict[str, object]
    ) -> None:
        """Subtle enough that a reader who finds 1,300 LOC of real source in
        `source_paths` will otherwise conclude the mode is wrong."""
        note = str(dossier["source_mode_note"])
        assert "PRODUCTION-USED" in note
        assert "never deployed" in note

    def test_it_names_the_branch_the_reference_lives_on(
        self, dossier: dict[str, object]
    ) -> None:
        """A source path with no branch would send a reader to `main`, where the
        V6 files do not exist and their migration slots have been reused."""
        paths = dossier["source_paths"]
        assert any("feat/v6-slice2-applied-state-admission" in p for p in paths)  # type: ignore[union-attr]
        assert any("feat/v6-slice1-deployment-credentials" in p for p in paths)  # type: ignore[union-attr]

    def test_it_records_why_sub_was_rejected_as_a_source(
        self, dossier: dict[str, object]
    ) -> None:
        """The comparison must be checked in, or the next reader repeats it — or
        worse, decides the other way on a shape match."""
        repositories = str(dossier["source_repositories"])
        assert "dotmac_sub" in repositories

    def test_it_claims_exactly_the_adoption_its_evidence_supports(
        self, dossier: dict[str, object]
    ) -> None:
        """This assertion used to read `audit-complete` / no evidence / no
        consumers, and was true when written.

        It stopped being true on 2026-08-21, when Vendor Control Plane merged
        69a877d6 and composed the module — and nothing went red, because the
        test asserted a SNAPSHOT of the answer rather than the PROPERTY. A
        snapshot of a fact about another repository ages silently; the property
        does not.

        The property is the two-directional ratchet: a package may not claim
        more than its consumers prove, and may not sit in a state weaker than
        its evidence supports. `_state_for` makes one contract consumer exactly
        `adopted`, so the status is derived here rather than restated.
        """
        consumers = dossier["contract_consumers"]
        assert consumers == ["dotmac_vendor_control_plane"]
        assert (
            dossier["status"]
            == ("audit-complete", "adopted", "reuse-proven")[
                min(len(consumers), 2)  # type: ignore[arg-type]
            ]
        )

        kinds = {row["kind"] for row in dossier["adoption_evidence"]}  # type: ignore[union-attr,index]
        assert kinds & evidence_schema.ADOPTION_PROVING_KINDS, (
            "an adoption state resting on installation rows alone is the "
            "`dotmac-tax` shape: a pin is installation, not adoption"
        )

    def test_it_does_not_claim_a_production_adoption_nobody_has_proven(
        self, dossier: dict[str, object]
    ) -> None:
        """Composition on Vendor's main branch is not a deployment.

        Governance ADR 0013 turns on that distinction, so it is asserted rather
        than left to prose a later editor can soften. A `deploy_run` row is what
        a production claim would look like; none exists because no such oracle
        has been produced.
        """
        kinds = {row["kind"] for row in dossier["adoption_evidence"]}  # type: ignore[union-attr,index]
        assert "deploy_run" not in kinds
        assert "NOT CLAIMED" in str(dossier["first_cutover"])

    def test_it_records_the_two_proofs_the_composition_still_owes(
        self, dossier: dict[str, object]
    ) -> None:
        shadow = str(dossier["shadow_and_drift"])
        assert "RAW SQL" in shadow
        assert "concurrency" in shadow

    def test_it_records_the_obligation_to_delete_the_abandoned_branches(
        self, dossier: dict[str, object]
    ) -> None:
        """Leaving them is both a misleading second implementation and a live
        rebase hazard, since `main` has reused their migration slots."""
        retirement = str(dossier["local_copy_retirement"])
        assert "DELETED" in retirement
        assert "v6-slice" in retirement
