"""Build-once database structure owned by Deployment Control.

Authored from the frozen migration lineage `dc_0001` to `dc_0017`, not from a
running database. Schema, owner and persistence plane are derived by the kernel
from the manifest, so this contribution cannot move or claim a table.
"""

from __future__ import annotations

from dotmac_kernel.product_database_catalog import (
    DatabaseColumnContractV1,
    DatabaseColumnGeneration,
    DatabaseRelationKind,
    ModuleDatabaseCatalogContributionV1,
    ModuleDatabaseTableContractV1,
    PostgresTypeContractV1,
    PostgresTypeKind,
)


def _base_type(name: str, formatted: str) -> PostgresTypeContractV1:
    return PostgresTypeContractV1(
        kind=PostgresTypeKind.BASE,
        schema="pg_catalog",
        name=name,
        formatted=formatted,
    )


_UUID = _base_type("uuid", "uuid")
_VARCHAR_80 = _base_type("varchar", "character varying(80)")
_BIGINT = _base_type("int8", "bigint")
_VARCHAR_20 = _base_type("varchar", "character varying(20)")
_VARCHAR_24 = _base_type("varchar", "character varying(24)")
_VARCHAR_40 = _base_type("varchar", "character varying(40)")
_VARCHAR_60 = _base_type("varchar", "character varying(60)")
_VARCHAR_64 = _base_type("varchar", "character varying(64)")
_VARCHAR_120 = _base_type("varchar", "character varying(120)")
_VARCHAR_128 = _base_type("varchar", "character varying(128)")
_VARCHAR_200 = _base_type("varchar", "character varying(200)")
_VARCHAR_500 = _base_type("varchar", "character varying(500)")
_VARCHAR_512 = _base_type("varchar", "character varying(512)")
_INTEGER = _base_type("int4", "integer")
_BOOLEAN = _base_type("bool", "boolean")
_TIMESTAMPTZ = _base_type("timestamptz", "timestamp with time zone")
_JSONB = _base_type("jsonb", "jsonb")
_TEXT = _base_type("text", "text")
_BYTEA = _base_type("bytea", "bytea")


def _column(
    name: str,
    ordinal: int,
    postgres_type: PostgresTypeContractV1,
    *,
    nullable: bool,
    default: str = "",
) -> DatabaseColumnContractV1:
    return DatabaseColumnContractV1(
        name=name,
        ordinal=ordinal,
        postgres_type=postgres_type,
        nullable=nullable,
        generation=(
            DatabaseColumnGeneration.DEFAULT
            if default
            else DatabaseColumnGeneration.NONE
        ),
        expression=default,
    )


def _table(
    name: str, columns: tuple[DatabaseColumnContractV1, ...]
) -> ModuleDatabaseTableContractV1:
    return ModuleDatabaseTableContractV1(
        name=name,
        relation_kind=DatabaseRelationKind.TABLE,
        columns=columns,
    )


database_catalog = ModuleDatabaseCatalogContributionV1(
    lineage_head="dc_0019_signed_orders",
    # The contribution contract requires canonical table-name order. Column
    # order remains physical ordinal order inside each table.
    tables=tuple(
        sorted(
            (
                _table(
                    "server_enrolments",
                    (
                        _column("server_id", 1, _UUID, nullable=False),
                        _column("code_hash", 2, _VARCHAR_64, nullable=True),
                        _column("expires_at", 3, _TIMESTAMPTZ, nullable=False),
                        _column("public_key", 4, _VARCHAR_512, nullable=True),
                    ),
                ),
                _table(
                    "servers",
                    (
                        _column("id", 1, _UUID, nullable=False),
                        _column("name", 2, _VARCHAR_120, nullable=False),
                        _column("status", 3, _VARCHAR_24, nullable=False),
                        _column("public_key", 4, _VARCHAR_512, nullable=True),
                        _column("key_fingerprint", 5, _VARCHAR_80, nullable=True),
                        _column("last_order_number", 6, _BIGINT, nullable=False),
                        _column("last_contact_at", 7, _TIMESTAMPTZ, nullable=True),
                        _column("agent_version", 8, _VARCHAR_60, nullable=True),
                        _column("free_disk_bytes", 9, _BIGINT, nullable=True),
                        _column("free_memory_bytes", 10, _BIGINT, nullable=True),
                        _column("running_images", 11, _JSONB, nullable=True),
                        _column("record_version", 12, _INTEGER, nullable=False),
                        _column(
                            "created_at",
                            13,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            14,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column("backup_state", 15, _JSONB, nullable=True),
                        _column("backup_reported_at", 16, _TIMESTAMPTZ, nullable=True),
                    ),
                ),
                _table(
                    "deployments",
                    (
                        _column("id", 1, _UUID, nullable=False),
                        _column("target_id", 2, _UUID, nullable=True),
                        _column("server_id", 3, _UUID, nullable=False),
                        _column("operation", 4, _VARCHAR_24, nullable=False),
                        _column("status", 5, _VARCHAR_24, nullable=False),
                        _column("order_number", 6, _BIGINT, nullable=True),
                        _column("image", 7, _VARCHAR_500, nullable=True),
                        _column(
                            "expected_running_image", 8, _VARCHAR_500, nullable=True
                        ),
                        _column("desired_revision", 9, _INTEGER, nullable=False),
                        _column("desired_spec", 10, _JSONB, nullable=False),
                        _column("source_deployment_id", 11, _UUID, nullable=True),
                        _column("closes_app", 12, _BOOLEAN, nullable=True),
                        _column("source_commit", 13, _VARCHAR_40, nullable=True),
                        _column("prepare_id", 14, _VARCHAR_64, nullable=True),
                        _column("backup_ref", 15, _VARCHAR_200, nullable=True),
                        _column("running_image", 16, _VARCHAR_500, nullable=True),
                        _column("result_code", 17, _VARCHAR_60, nullable=True),
                        _column("database_changed", 18, _BOOLEAN, nullable=True),
                        _column("backup_at", 19, _TIMESTAMPTZ, nullable=True),
                        _column("reopened_at", 20, _TIMESTAMPTZ, nullable=True),
                        _column("measured", 21, _JSONB, nullable=True),
                        _column("free_bytes", 22, _BIGINT, nullable=True),
                        _column("requested_by", 23, _VARCHAR_200, nullable=True),
                        _column("ordered_by", 24, _VARCHAR_200, nullable=True),
                        _column("ordered_at", 25, _TIMESTAMPTZ, nullable=True),
                        _column("not_after", 26, _TIMESTAMPTZ, nullable=True),
                        _column("started_at", 27, _TIMESTAMPTZ, nullable=True),
                        _column("finished_at", 28, _TIMESTAMPTZ, nullable=True),
                        _column("record_version", 29, _INTEGER, nullable=False),
                        _column(
                            "created_at",
                            30,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            31,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column("sent_at", 32, _TIMESTAMPTZ, nullable=True),
                        _column("database_state", 33, _VARCHAR_20, nullable=True),
                        _column(
                            "restore_loses_work_since",
                            34,
                            _TIMESTAMPTZ,
                            nullable=True,
                        ),
                        _column("confirm_seconds", 35, _INTEGER, nullable=True),
                        _column("confirm_by", 36, _TIMESTAMPTZ, nullable=True),
                        _column("confirmed_at", 37, _TIMESTAMPTZ, nullable=True),
                        _column("signed_payload", 38, _TEXT, nullable=True),
                        _column("signature", 39, _VARCHAR_120, nullable=True),
                        _column("signed_at", 40, _TIMESTAMPTZ, nullable=True),
                    ),
                ),
                _table(
                    "deployment_steps",
                    (
                        _column("id", 1, _UUID, nullable=False),
                        _column("deployment_id", 2, _UUID, nullable=False),
                        _column("name", 3, _VARCHAR_60, nullable=False),
                        _column("state", 4, _VARCHAR_24, nullable=False),
                        _column("reported_at", 5, _TIMESTAMPTZ, nullable=False),
                        _column(
                            "created_at",
                            6,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            7,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                    ),
                ),
                # dc_0013 entries are kept in canonical table-name order below.
                _table(
                    "attestation_root_descriptors",
                    (
                        _column("enrolment_id", 1, _UUID, nullable=False),
                        _column("issuer", 2, _VARCHAR_200, nullable=False),
                        _column("attestation_key_id", 3, _VARCHAR_200, nullable=False),
                        _column("evidence_purpose", 4, _VARCHAR_200, nullable=False),
                        _column("not_after", 5, _TIMESTAMPTZ, nullable=False),
                        _column(
                            "created_at",
                            6,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            7,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                    ),
                ),
                _table(
                    "attestation_subject_locks",
                    (
                        _column("custody_domain", 1, _VARCHAR_40, nullable=False),
                        _column("subject", 2, _VARCHAR_200, nullable=False),
                        _column(
                            "created_at",
                            3,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            4,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                    ),
                ),
                _table(
                    "target_admission_policies",
                    (
                        _column("id", 1, _UUID, nullable=False),
                        _column("target_id", 2, _UUID, nullable=False),
                        _column("host_association_id", 3, _UUID, nullable=False),
                        _column(
                            "candidate_root_subject", 4, _VARCHAR_200, nullable=False
                        ),
                        _column("candidate_audience", 5, _VARCHAR_200, nullable=False),
                        _column("installed_audience", 6, _VARCHAR_200, nullable=False),
                        _column(
                            "expected_foundation_package",
                            7,
                            _VARCHAR_200,
                            nullable=False,
                        ),
                        _column("effective_at", 8, _TIMESTAMPTZ, nullable=False),
                        _column("authority", 9, _VARCHAR_200, nullable=False),
                        _column(
                            "created_at",
                            10,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            11,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                    ),
                ),
                _table(
                    "target_admission_policy_closures",
                    (
                        _column("policy_id", 1, _UUID, nullable=False),
                        _column("closed_at", 2, _TIMESTAMPTZ, nullable=False),
                        _column("authority", 3, _VARCHAR_200, nullable=False),
                        _column("successor_id", 4, _UUID, nullable=True),
                        _column(
                            "created_at",
                            5,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            6,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                    ),
                ),
                _table(
                    "target_current_admission_policies",
                    (
                        _column("target_id", 1, _UUID, nullable=False),
                        _column("policy_id", 2, _UUID, nullable=False),
                        _column(
                            "created_at",
                            3,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            4,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                    ),
                ),
                _table(
                    "target_current_hosts",
                    (
                        _column("target_id", 1, _UUID, nullable=False),
                        _column("association_id", 2, _UUID, nullable=False),
                        _column(
                            "created_at",
                            3,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            4,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                    ),
                ),
                _table(
                    "target_host_association_closures",
                    (
                        _column("association_id", 1, _UUID, nullable=False),
                        _column("closed_at", 2, _TIMESTAMPTZ, nullable=False),
                        _column("authority", 3, _VARCHAR_200, nullable=False),
                        _column("successor_id", 4, _UUID, nullable=True),
                        _column(
                            "created_at",
                            5,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            6,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                    ),
                ),
                _table(
                    "target_host_associations",
                    (
                        _column("id", 1, _UUID, nullable=False),
                        _column("target_id", 2, _UUID, nullable=False),
                        _column("host_id", 3, _VARCHAR_200, nullable=False),
                        _column("bound_at", 4, _TIMESTAMPTZ, nullable=False),
                        _column("authority", 5, _VARCHAR_200, nullable=False),
                        _column(
                            "created_at",
                            6,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            7,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                    ),
                ),
                _table(
                    "attestation_current_roots",
                    (
                        _column("custody_domain", 1, _VARCHAR_40, nullable=False),
                        _column("subject", 2, _VARCHAR_200, nullable=False),
                        _column("current_fingerprint", 3, _VARCHAR_128, nullable=False),
                        _column(
                            "created_at",
                            4,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            5,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                    ),
                ),
                _table(
                    "attestation_enrolments",
                    (
                        _column("id", 1, _UUID, nullable=False),
                        _column("custody_domain", 2, _VARCHAR_40, nullable=False),
                        _column("subject", 3, _VARCHAR_200, nullable=False),
                        _column("public_key_b64", 4, _VARCHAR_200, nullable=False),
                        _column(
                            "public_key_fingerprint", 5, _VARCHAR_128, nullable=False
                        ),
                        _column("algorithm", 6, _VARCHAR_60, nullable=False),
                        _column("key_custody_pointer", 7, _VARCHAR_512, nullable=False),
                        _column(
                            "supersedes_fingerprint", 8, _VARCHAR_128, nullable=True
                        ),
                        _column("enrolled_at", 9, _TIMESTAMPTZ, nullable=False),
                        _column("enrolment_authority", 10, _VARCHAR_60, nullable=False),
                        _column("enrolment_envelope", 11, _JSONB, nullable=True),
                        _column(
                            "created_at",
                            12,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            13,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                    ),
                ),
                _table(
                    "attestation_fingerprint_closures",
                    (
                        _column("fingerprint", 1, _VARCHAR_128, nullable=False),
                        _column("closure_kind", 2, _VARCHAR_20, nullable=False),
                        _column("closed_at", 3, _TIMESTAMPTZ, nullable=False),
                        _column("closure_authority", 4, _VARCHAR_60, nullable=False),
                        _column("closure_reason", 5, _VARCHAR_500, nullable=True),
                        _column(
                            "superseded_by_fingerprint", 6, _VARCHAR_128, nullable=True
                        ),
                        _column(
                            "created_at",
                            7,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            8,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                    ),
                ),
                _table(
                    "deployment_plans",
                    (
                        _column("id", 1, _UUID, nullable=False),
                        _column("target_id", 2, _UUID, nullable=False),
                        _column("sequence", 3, _INTEGER, nullable=False),
                        _column("status", 4, _VARCHAR_24, nullable=False),
                        _column("snapshot", 5, _JSONB, nullable=True),
                        _column("desired_revision", 6, _INTEGER, nullable=False),
                        # dc_0001 created VARCHAR(64); dc_0002 establishes this final
                        # post-lineage-head width without rewriting existing values.
                        _column("plan_digest", 7, _VARCHAR_128, nullable=True),
                        _column("requires_approval", 8, _BOOLEAN, nullable=False),
                        _column("approval_policy_code", 9, _VARCHAR_120, nullable=True),
                        _column("approval_policy_version", 10, _INTEGER, nullable=True),
                        _column(
                            "approval_decision_ref", 11, _VARCHAR_200, nullable=True
                        ),
                        _column("approved_at", 12, _TIMESTAMPTZ, nullable=True),
                        _column("superseded_by_id", 13, _UUID, nullable=True),
                        _column("record_version", 14, _INTEGER, nullable=False),
                        _column(
                            "created_at",
                            15,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            16,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        # dc_0003 APPENDS these four. PostgreSQL assigns `attnum` in
                        # ADD COLUMN order, so they sit after the timestamps rather
                        # than beside `plan_digest` where a reader would expect them —
                        # this declaration records the physical truth, not the tidy
                        # one, because the clean-room comparison is against a migrated
                        # database.
                        _column("operation", 17, _VARCHAR_20, nullable=True),
                        _column(
                            "execution_plan_digest", 18, _VARCHAR_128, nullable=True
                        ),
                        _column("authorized_operation", 19, _VARCHAR_20, nullable=True),
                        _column(
                            "authorized_execution_plan_digest",
                            20,
                            _VARCHAR_128,
                            nullable=True,
                        ),
                        # dc_0004 APPENDS these four, after dc_0003's, for the same
                        # physical reason. Deliberately NO image column here: the
                        # authorized image set lives inside `snapshot` (ordinal 5),
                        # which is the document `plan_digest` covers.
                        _column(
                            "approval_decision_status", 21, _VARCHAR_24, nullable=True
                        ),
                        _column("approval_revoked_at", 22, _TIMESTAMPTZ, nullable=True),
                        _column(
                            "approval_revocation_ref", 23, _VARCHAR_200, nullable=True
                        ),
                        _column(
                            "approval_revocation_reason",
                            24,
                            _VARCHAR_200,
                            nullable=True,
                        ),
                        _column(
                            "purpose",
                            25,
                            _VARCHAR_40,
                            nullable=False,
                        ),
                    ),
                ),
                _table(
                    "deployment_targets",
                    (
                        _column("id", 1, _UUID, nullable=False),
                        _column("target_ref", 2, _VARCHAR_200, nullable=False),
                        _column("subject_ref", 3, _VARCHAR_200, nullable=False),
                        _column("product_code", 4, _VARCHAR_120, nullable=False),
                        _column("environment", 5, _VARCHAR_60, nullable=False),
                        _column("status", 6, _VARCHAR_24, nullable=False),
                        _column("desired_release_ref", 7, _VARCHAR_200, nullable=True),
                        _column("desired_spec", 8, _JSONB, nullable=True),
                        _column("licence_ref", 9, _VARCHAR_200, nullable=True),
                        _column("brand_profile_ref", 10, _VARCHAR_200, nullable=True),
                        _column("desired_revision", 11, _INTEGER, nullable=False),
                        _column(
                            "observed_release_ref", 12, _VARCHAR_200, nullable=True
                        ),
                        _column(
                            "observed_spec_digest", 13, _VARCHAR_128, nullable=True
                        ),
                        _column("observed_revision", 14, _INTEGER, nullable=True),
                        _column("last_observed_at", 15, _TIMESTAMPTZ, nullable=True),
                        _column("record_version", 16, _INTEGER, nullable=False),
                        _column(
                            "created_at",
                            17,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            18,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        # dc_0004 appends the declared authorized image set here, on
                        # the TARGET, where desired state is mutable and revisioned.
                        _column("desired_images", 19, _JSONB, nullable=True),
                        # dc_0006 appends the trusted execution high-water coordinate.
                        _column("last_execution_sequence", 20, _INTEGER, nullable=True),
                        _column(
                            "last_execution_attempt_no", 21, _INTEGER, nullable=True
                        ),
                        _column(
                            "last_execution_state_digest",
                            22,
                            _VARCHAR_128,
                            nullable=True,
                        ),
                        _column("server_id", 23, _UUID, nullable=True),
                        _column(
                            "second_person",
                            24,
                            _BOOLEAN,
                            nullable=False,
                            default="false",
                        ),
                        _column(
                            "confirm_minutes",
                            25,
                            _INTEGER,
                            nullable=False,
                            default="0",
                        ),
                    ),
                ),
                _table(
                    "observation_attempts",
                    (
                        _column("id", 1, _UUID, nullable=False),
                        _column("received_at", 2, _TIMESTAMPTZ, nullable=False),
                        _column("raw_body", 3, _BYTEA, nullable=True),
                        _column("raw_body_truncated", 4, _BOOLEAN, nullable=False),
                        _column("raw_body_digest", 5, _VARCHAR_128, nullable=True),
                        _column("signature_status", 6, _VARCHAR_20, nullable=False),
                        _column(
                            "eligibility_at_receipt", 7, _VARCHAR_20, nullable=False
                        ),
                        _column("key_id", 8, _VARCHAR_200, nullable=True),
                        _column(
                            "authenticated_target_ref", 9, _VARCHAR_200, nullable=True
                        ),
                        _column("claimed_target_ref", 10, _VARCHAR_200, nullable=True),
                        _column("report_id", 11, _VARCHAR_200, nullable=True),
                        _column("disposition", 12, _VARCHAR_40, nullable=False),
                        _column("receipt_id", 13, _UUID, nullable=True),
                        _column(
                            "created_at",
                            14,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            15,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                    ),
                ),
                _table(
                    "observation_receipts",
                    (
                        _column("id", 1, _UUID, nullable=False),
                        _column(
                            "authenticated_target_ref", 2, _VARCHAR_200, nullable=False
                        ),
                        _column("report_id", 3, _VARCHAR_200, nullable=False),
                        _column("payload", 4, _BYTEA, nullable=True),
                        _column("payload_digest", 5, _VARCHAR_128, nullable=True),
                        _column("key_id", 6, _VARCHAR_200, nullable=False),
                        _column("first_received_at", 7, _TIMESTAMPTZ, nullable=False),
                        _column("original_verdict", 8, _VARCHAR_40, nullable=False),
                        _column("observed_release_ref", 9, _VARCHAR_200, nullable=True),
                        _column(
                            "observed_spec_digest", 10, _VARCHAR_128, nullable=True
                        ),
                        _column(
                            "created_at",
                            11,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            12,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        # dc_0006 appends the signed execution coordinate and the
                        # substantive-state digest carried by this canonical receipt.
                        _column("execution_sequence", 13, _INTEGER, nullable=True),
                        _column("attempt_no", 14, _INTEGER, nullable=True),
                        _column(
                            "observed_state_digest", 15, _VARCHAR_128, nullable=True
                        ),
                    ),
                ),
                _table(
                    "recovery_grants",
                    (
                        _column("id", 1, _UUID, nullable=False),
                        _column("grant_id", 2, _VARCHAR_200, nullable=False),
                        _column("target_id", 3, _UUID, nullable=False),
                        _column("product_code", 4, _VARCHAR_120, nullable=False),
                        _column("environment", 5, _VARCHAR_60, nullable=False),
                        _column(
                            "recovery_execution_plan_digest",
                            6,
                            _VARCHAR_128,
                            nullable=False,
                        ),
                        _column(
                            "recovery_bundle_digest", 7, _VARCHAR_128, nullable=False
                        ),
                        _column(
                            "incumbent_prestate_digest", 8, _VARCHAR_128, nullable=False
                        ),
                        # The signed document itself. The five columns above are a
                        # lookup projection of terms inside it; this is the authority.
                        _column("grant_envelope", 9, _JSONB, nullable=False),
                        _column("not_before", 10, _TIMESTAMPTZ, nullable=False),
                        _column("issued_at", 11, _TIMESTAMPTZ, nullable=False),
                        _column("expires_at", 12, _TIMESTAMPTZ, nullable=False),
                        # Revocation is a state change; the row stays so the trail can
                        # still answer who withdrew this grant and when.
                        _column("revoked_at", 13, _TIMESTAMPTZ, nullable=True),
                        _column("revocation_ref", 14, _VARCHAR_200, nullable=True),
                        _column("revocation_reason", 15, _VARCHAR_500, nullable=True),
                        _column("record_version", 16, _INTEGER, nullable=False),
                        _column(
                            "created_at",
                            17,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            18,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        # dc_0009. Ordinal 19 because `ALTER TABLE ADD COLUMN` appends:
                        # it sits after the timestamps rather than beside the digest it
                        # describes, the same way dc_0007's four columns did.
                        #
                        # NULLABLE. Foundation owns the identity and Control requires
                        # it, but a row written before this term must remain
                        # DISTINGUISHABLE so it can be refused as historical. NOT NULL
                        # with a default would make absence unrepresentable and recreate
                        # the defect `incumbent_prestate_digest` shows one column over.
                        _column(
                            "incumbent_prestate_discriminator",
                            19,
                            _VARCHAR_128,
                            nullable=True,
                        ),
                    ),
                ),
                _table(
                    "rehearsal_grants",
                    (
                        _column("id", 1, _UUID, nullable=False),
                        _column("grant_id", 2, _VARCHAR_512, nullable=False),
                        _column(
                            "single_use_reference", 3, _VARCHAR_512, nullable=False
                        ),
                        _column("state", 4, _VARCHAR_20, nullable=False),
                        _column("revoked_at", 5, _TIMESTAMPTZ, nullable=True),
                        _column("revocation_ref", 6, _VARCHAR_200, nullable=True),
                        _column("spent_at", 7, _TIMESTAMPTZ, nullable=True),
                        _column(
                            "created_at",
                            8,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            9,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                    ),
                ),
                _table(
                    "rehearsal_issuer_authorizations",
                    (
                        _column("id", 1, _UUID, nullable=False),
                        _column("authorization_id", 2, _VARCHAR_512, nullable=False),
                        _column(
                            "single_use_reference", 3, _VARCHAR_512, nullable=False
                        ),
                        _column("lease_id", 4, _VARCHAR_512, nullable=False),
                        _column("plan_id", 5, _UUID, nullable=False),
                        _column("target_id", 6, _UUID, nullable=False),
                        _column(
                            "controller_fingerprint", 7, _VARCHAR_512, nullable=False
                        ),
                        _column(
                            "harness_evidence_digest", 8, _VARCHAR_128, nullable=False
                        ),
                        # The verbatim signed C1 envelope; every other column
                        # here is a lookup projection of terms inside it.
                        _column("authorization_envelope", 9, _JSONB, nullable=False),
                        _column("not_before", 10, _TIMESTAMPTZ, nullable=False),
                        _column("issued_at", 11, _TIMESTAMPTZ, nullable=False),
                        _column("expires_at", 12, _TIMESTAMPTZ, nullable=False),
                        _column("state", 13, _VARCHAR_20, nullable=False),
                        _column("revoked_at", 14, _TIMESTAMPTZ, nullable=True),
                        _column("revocation_ref", 15, _VARCHAR_200, nullable=True),
                        _column("spent_at", 16, _TIMESTAMPTZ, nullable=True),
                        _column(
                            "created_at",
                            17,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            18,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                    ),
                ),
                _table(
                    "rollout_attempt_settlements",
                    (
                        _column("id", 1, _UUID, nullable=False),
                        _column("attempt_id", 2, _UUID, nullable=False),
                        _column("outcome", 3, _VARCHAR_20, nullable=False),
                        _column("integrator_ref", 4, _VARCHAR_200, nullable=True),
                        _column("error_code", 5, _VARCHAR_60, nullable=True),
                        _column("detail", 6, _TEXT, nullable=True),
                        _column("settled_at", 7, _TIMESTAMPTZ, nullable=True),
                        _column(
                            "created_at",
                            8,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            9,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                    ),
                ),
                _table(
                    "rollout_attempts",
                    (
                        _column("id", 1, _UUID, nullable=False),
                        _column("rollout_id", 2, _UUID, nullable=False),
                        _column("attempt_no", 3, _INTEGER, nullable=False),
                        _column("outcome", 4, _VARCHAR_20, nullable=False),
                        _column("integrator_ref", 5, _VARCHAR_200, nullable=True),
                        _column("error_code", 6, _VARCHAR_60, nullable=True),
                        _column("detail", 7, _TEXT, nullable=True),
                        _column("dispatched_at", 8, _TIMESTAMPTZ, nullable=True),
                        _column("settled_at", 9, _TIMESTAMPTZ, nullable=True),
                        _column(
                            "created_at",
                            10,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            11,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        # dc_0007 appends the exact signed attempt coordinate. NULL is
                        # reserved for pre-a11 history; the existing append-only
                        # trigger makes the value immutable after INSERT.
                        _column("dispatch_envelope", 12, _JSONB, nullable=True),
                    ),
                ),
                _table(
                    "rollouts",
                    (
                        _column("id", 1, _UUID, nullable=False),
                        _column("rollout_ref", 2, _VARCHAR_200, nullable=False),
                        _column("target_id", 3, _UUID, nullable=False),
                        _column("plan_id", 4, _UUID, nullable=False),
                        _column("status", 5, _VARCHAR_24, nullable=False),
                        _column("reason", 6, _TEXT, nullable=True),
                        _column("completed_at", 7, _TIMESTAMPTZ, nullable=True),
                        _column("record_version", 8, _INTEGER, nullable=False),
                        _column(
                            "created_at",
                            9,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            10,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        # dc_0005 appends the immutable portable authorization.
                        _column("authorization_envelope", 11, _JSONB, nullable=True),
                        # dc_0006 appends the per-target monotonic execution coordinate.
                        _column("execution_sequence", 12, _INTEGER, nullable=True),
                    ),
                ),
                _table(
                    "target_credentials",
                    (
                        _column("id", 1, _UUID, nullable=False),
                        _column("target_id", 2, _UUID, nullable=False),
                        _column("key_id", 3, _VARCHAR_200, nullable=False),
                        _column("public_key_b64", 4, _VARCHAR_200, nullable=False),
                        _column(
                            "public_key_fingerprint", 5, _VARCHAR_128, nullable=False
                        ),
                        _column("status", 6, _VARCHAR_20, nullable=False),
                        _column("activated_at", 7, _TIMESTAMPTZ, nullable=True),
                        _column("retired_at", 8, _TIMESTAMPTZ, nullable=True),
                        _column("revoked_at", 9, _TIMESTAMPTZ, nullable=True),
                        _column("revocation_reason", 10, _VARCHAR_200, nullable=True),
                        _column(
                            "enrollment_authority", 11, _VARCHAR_60, nullable=False
                        ),
                        _column(
                            "created_at",
                            12,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        _column(
                            "updated_at",
                            13,
                            _TIMESTAMPTZ,
                            nullable=False,
                            default="now()",
                        ),
                        # dc_0006 appends the exact verification interpretation. NULL
                        # is only for legacy rows whose algorithm was never recorded.
                        _column("algorithm", 14, _VARCHAR_60, nullable=True),
                        _column("purpose", 15, _VARCHAR_60, nullable=True),
                    ),
                ),
            ),
            key=lambda table: table.name,
        )
    ),
)


__all__ = ["database_catalog"]
