"""An organisation's side of what the engine moves and remembers.

Tables under forced row security beside the platform's, each row tied to one
organisation and every key to a connection composite with it. NEW RIGHTS:
``app_user`` gets SELECT and INSERT on these tables, UPDATE only on the working
columns (none on the poll failure history, held calls or step secrets) and
DELETE only on those three, which are removed once old, checked or finished,
and on receipts that are finished, blanked and over 30 days old, which retention
removes (a hold refuses it). A rule on receipts and deliveries lets content only
be blanked (finished, over a day old, no hold) and keeps finished rows as they
are, and placing a hold locks the row it holds; and
EXECUTE on the dispatch snapshot check they use. Going back is refused while an
organisation's row exists.

Revision ID: ig_0024_organisation_engine
Revises: ig_0022_organisations
Create Date: 2026-12-24
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "ig_0024_organisation_engine"
down_revision = "ig_0022_organisations"
branch_labels = None
depends_on = None

_SCHEMA = "mod_intg"
_INSTALLATIONS = "tenant_connector_installations"
_BINDINGS = "tenant_capability_bindings"
_REVISIONS = "tenant_connector_config_revisions"
_RECEIPTS = "tenant_inbox_receipts"
_DELIVERIES = "tenant_delivery_attempts"
_CHECKPOINTS = "tenant_polling_checkpoints"
_FAILURES = "tenant_polling_attempt_failures"
_HELD = "tenant_held_calls"
_OPERATIONS = "tenant_provision_operations"
_STEPS = "tenant_provision_step_attempts"
_STEP_SECRETS = "tenant_provision_step_secrets"
_TABLES = (
    _RECEIPTS,
    _DELIVERIES,
    _CHECKPOINTS,
    _FAILURES,
    _HELD,
    _OPERATIONS,
    _STEPS,
    _STEP_SECRETS,
    "tenant_receipt_legal_holds",
    "tenant_delivery_legal_holds",
)
_HOLD_WORKING = "released_at, released_by, release_reason"
#: The only columns the engine changes. What a row is about (ids, connection,
#: event, key, digest, payload, who checked it) stays as it was written.
_WORKING = {
    _RECEIPTS: (
        "state, attempt_count, consequence_json, error_code, error_detail, "
        "leased_until, next_attempt_at, processed_at, payload_json, headers_json"
    ),
    _DELIVERIES: (
        "state, attempt_count, next_attempt_at, leased_until, error_code, "
        "error_detail, provider_reference, provider_status_code, result_json, "
        "delivered_at, terminal_at, payload_json"
    ),
    _CHECKPOINTS: (
        "version, cursor_json, advanced_at, attempt_count, next_attempt_at, "
        "last_attempt_at, last_success_at, last_failure_at, last_failure_code"
    ),
    _OPERATIONS: (
        "state, plan_validated_at, plan_attempt_count, leased_until, "
        "next_attempt_at, cancel_requested_at, cancel_reason, error_code, "
        "finished_at"
    ),
    _STEPS: (
        "state, next_action, attempt_count, leased_until, next_attempt_at, "
        "provider_operation_ref, evidence_json, error_code, finished_at"
    ),
    "tenant_receipt_legal_holds": _HOLD_WORKING,
    "tenant_delivery_legal_holds": _HOLD_WORKING,
}
#: Rows the engine removes. Everything else it only marks.
_REMOVED = (_FAILURES, _HELD, _STEP_SECRETS, _RECEIPTS)
_SNAPSHOT_CHECK = "mod_intg.valid_dispatch_snapshot(jsonb)"
_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
_ORIGIN_RULE = (
    "(verification_connector_key IS NULL AND verification_manifest_digest "
    "IS NULL AND verification_config_revision_id IS NULL AND "
    "verification_config_digest IS NULL AND verification_mode IS NULL) OR "
    "(verification_connector_key IS NOT NULL AND "
    "length(trim(verification_connector_key)) > 0 AND "
    "verification_connector_key = trim(verification_connector_key) AND "
    "verification_manifest_digest IS NOT NULL AND "
    "length(verification_manifest_digest) = 64 AND verification_mode IS NOT"
    " NULL AND verification_mode IN ('ingress', 'poll') AND "
    "((verification_config_revision_id IS NULL AND "
    "verification_config_digest IS NULL) OR "
    "(verification_config_revision_id IS NOT NULL AND "
    "verification_config_digest IS NOT NULL AND "
    "length(verification_config_digest) = 64)))"
)


_HOLD_FUNCTIONS = (
    "mod_intg.require_tenant_receipt_for_legal_hold()",
    "mod_intg.refuse_held_tenant_receipt_delete()",
    "mod_intg.require_tenant_delivery_for_legal_hold()",
)
_CONTENT_FUNCTIONS = (
    "guard_tenant_receipt_content",
    "guard_tenant_delivery_content",
)
#: The database's lower bounds. The keeping times are settings of the app and
#: can only be longer (`retention.RetentionPolicy` refuses a shorter one).
_BLANK_AFTER = "1 day"
_REMOVE_AFTER = "30 days"
_MARK = "__dotmac_redacted__"


def _marker(column: str, *names: str) -> str:
    """SQL: `column` is the blanked marker and nothing else."""
    allowed = ", ".join(f"'{name}'" for name in names)
    # CASE, so that taking keys away is never tried on a value that has none.
    return (
        f"CASE WHEN jsonb_typeof(NEW.{column}->'{_MARK}') = 'object' "
        f"THEN NEW.{column} - '{_MARK}' = '{{}}'::jsonb "
        f"AND (NEW.{column}->'{_MARK}') - ARRAY[{allowed}]::text[] "
        "= '{}'::jsonb ELSE false END"
    )


_PAYLOAD_MARK = (
    "redacted_at",
    "retention_days",
    "legal_policy_owner",
    "payload_digest",
    "key_count",
)


def _content_rule(
    table: str,
    *,
    function: str,
    finished: tuple[str, ...],
    closed: str,
    content: tuple[str, ...],
    others: dict[str, tuple[str, ...]],
    age: str,
    holds: str,
    held_column: str,
) -> None:
    """Content only becomes the blanked marker; a closed row stays as it is.

    `content` is what was received or is to be sent: it changes in that one way
    only. `others` are what became of it: in that same change they stay, become
    empty or become a marker. `finished` states may be blanked, `closed` may
    change in no other way.
    """
    changed = " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in content)
    may = [_marker("payload_json", *_PAYLOAD_MARK)]
    may.append(
        f"NEW.payload_json->'{_MARK}'->>'payload_digest' "
        "IS NOT DISTINCT FROM OLD.payload_digest"
    )
    for column, names in others.items():
        may.append(
            f"(NEW.{column} IS NOT DISTINCT FROM OLD.{column} "
            f"OR NEW.{column} IS NULL OR NEW.{column} = 'null'::jsonb "
            f"OR {_marker(column, *names)})"
        )
    states = ", ".join(f"'{state}'" for state in finished)
    columns = ", ".join(f"'{c}'" for c in ("payload_json", *others))
    op.execute(
        f"""
        CREATE FUNCTION {_SCHEMA}.{function}()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF {changed} THEN
                IF NOT (
                    OLD.state IN ({states})
                    AND OLD.payload_json IS NOT NULL
                    AND jsonb_typeof(OLD.payload_json->'{_MARK}')
                        IS DISTINCT FROM 'object'
                    AND {" AND ".join(may)}
                    AND to_jsonb(NEW) - ARRAY[{columns}]
                        = to_jsonb(OLD) - ARRAY[{columns}]
                ) THEN
                    RAISE EXCEPTION 'integration_content_is_fixed'
                        USING ERRCODE = 'check_violation';
                END IF;
                IF OLD.{age} > now() - interval '{_BLANK_AFTER}' THEN
                    RAISE EXCEPTION 'integration_content_not_expired'
                        USING ERRCODE = 'check_violation';
                END IF;
                IF EXISTS (
                    SELECT 1 FROM mod_intg.{holds}
                    WHERE tenant_id = OLD.tenant_id AND {held_column} = OLD.id
                      AND released_at IS NULL
                ) THEN
                    RAISE EXCEPTION 'integration_content_held'
                        USING ERRCODE = 'check_violation';
                END IF;
            ELSIF OLD.state = '{closed}' AND to_jsonb(NEW) <> to_jsonb(OLD) THEN
                RAISE EXCEPTION 'integration_finished_row_stays'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        f"CREATE TRIGGER trg_{table}_content BEFORE UPDATE ON mod_intg.{table} "
        f"FOR EACH ROW EXECUTE FUNCTION {_SCHEMA}.{function}();"
    )
    op.execute(f"REVOKE ALL ON FUNCTION {_SCHEMA}.{function}() FROM PUBLIC;")


def _content_rules() -> None:
    _content_rule(
        _RECEIPTS,
        function=_CONTENT_FUNCTIONS[0],
        finished=("processed",),
        closed="processed",
        content=("payload_json", "headers_json"),
        others={
            "headers_json": ("redacted_at", "header_names"),
            "consequence_json": (
                "redacted_at",
                "consequence_digest",
                "consequence_keys",
            ),
        },
        age="received_at",
        holds="tenant_receipt_legal_holds",
        held_column="receipt_id",
    )
    _content_rule(
        _DELIVERIES,
        function=_CONTENT_FUNCTIONS[1],
        finished=("delivered", "dead_letter", "reconciliation_required"),
        closed="delivered",
        content=("payload_json",),
        others={"result_json": ()},
        age="created_at",
        holds="tenant_delivery_legal_holds",
        held_column="delivery_id",
    )


def _text(name: str, length: int, *, null: bool = False) -> sa.Column[Any]:
    return sa.Column(name, sa.String(length), nullable=null)


def _state(default: str) -> sa.Column[Any]:
    return sa.Column("state", sa.String(32), nullable=False, server_default=default)


def _count(name: str, default: str = "0") -> sa.Column[Any]:
    return sa.Column(name, sa.Integer(), nullable=False, server_default=default)


def _json(name: str) -> sa.Column[Any]:
    return sa.Column(name, _JSON, nullable=True)


def _time(name: str) -> sa.Column[Any]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=True)


def _now(name: str) -> sa.Column[Any]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def _of_tenant(prefix: str) -> list[sa.Constraint]:
    return [
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{prefix}_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{prefix}_id"),
    ]


def _own(prefix: str, column: str, target: str, name: str) -> sa.Constraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{_SCHEMA}.{target}.tenant_id", f"{_SCHEMA}.{target}.id"],
        ondelete="CASCADE",
        name=f"fk_{prefix}_{name}",
    )


def _index(name: str, table: str, *columns: str) -> None:
    op.create_index(name, table, ["tenant_id", *columns], schema=_SCHEMA)


def _receipts() -> None:
    prefix = "tenant_receipts"
    op.create_table(
        _RECEIPTS,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("capability_binding_id", sa.Uuid(), nullable=False),
        _text("provider_event_id", 240),
        _text("event_type", 160),
        _text("payload_digest", 64),
        _json("payload_json"),
        _json("headers_json"),
        _text("verification_connector_key", 120, null=True),
        _text("verification_manifest_digest", 64, null=True),
        sa.Column("verification_config_revision_id", sa.Uuid(), nullable=True),
        _text("verification_config_digest", 64, null=True),
        _text("verification_mode", 16, null=True),
        _state("verified"),
        _count("attempt_count"),
        _json("consequence_json"),
        _text("error_code", 120, null=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        _time("leased_until"),
        _time("next_attempt_at"),
        _json("delivery_snapshot_json"),
        _text("delivery_fingerprint", 64, null=True),
        _text("delivery_idempotency_key", 240, null=True),
        _text("correlation_id", 120, null=True),
        _text("product_acceptance", 32, null=True),
        _text("product_ref", 240, null=True),
        _text("destination_application", 160, null=True),
        sa.Column("destination_contract_version", sa.Integer(), nullable=True),
        sa.Column("destination_revision_id", sa.Uuid(), nullable=True),
        _now("received_at"),
        _time("processed_at"),
        *_of_tenant(prefix),
        _own(prefix, "installation_id", _INSTALLATIONS, "installation"),
        _own(prefix, "capability_binding_id", _BINDINGS, "binding"),
        # The origin it names is this organisation's revision or nothing.
        sa.ForeignKeyConstraint(
            ["tenant_id", "verification_config_revision_id"],
            [f"{_SCHEMA}.{_REVISIONS}.tenant_id", f"{_SCHEMA}.{_REVISIONS}.id"],
            name=f"fk_{prefix}_origin_revision",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "capability_binding_id",
            "provider_event_id",
            name="uq_tenant_receipts_binding_event",
        ),
        sa.CheckConstraint(
            "state IN ('verified', 'processing', 'processed', 'retryable', "
            "'reconciliation_required', 'dead_letter')",
            name="ck_tenant_receipts_state",
        ),
        sa.CheckConstraint(_ORIGIN_RULE, name="ck_tenant_receipts_origin"),
        sa.CheckConstraint(
            "verification_manifest_digest IS NULL "
            "OR verification_manifest_digest ~ '^[0-9a-f]{64}$'",
            name="ck_tenant_receipts_origin_digest",
        ),
        sa.CheckConstraint(
            "verification_config_digest IS NULL "
            "OR verification_config_digest ~ '^[0-9a-f]{64}$'",
            name="ck_tenant_receipts_origin_config_digest",
        ),
        sa.CheckConstraint(
            "mod_intg.valid_dispatch_snapshot(delivery_snapshot_json) IS TRUE",
            name="ck_tenant_receipts_dispatch_snapshot",
        ),
        schema=_SCHEMA,
    )
    _index("ix_tenant_receipts_state_received", _RECEIPTS, "state", "received_at")
    _index(
        "ix_tenant_receipts_due",
        _RECEIPTS,
        "state",
        "next_attempt_at",
        "leased_until",
    )


def _deliveries() -> None:
    prefix = "tenant_deliveries"
    op.create_table(
        _DELIVERIES,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("capability_binding_id", sa.Uuid(), nullable=True),
        _text("event_type", 160),
        _text("idempotency_key", 240),
        _text("payload_digest", 64),
        _json("payload_json"),
        _state("pending"),
        _count("attempt_count"),
        _time("next_attempt_at"),
        _time("leased_until"),
        _text("error_code", 120, null=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        _text("provider_reference", 500, null=True),
        sa.Column("provider_status_code", sa.Integer(), nullable=True),
        _json("result_json"),
        _now("created_at"),
        _time("delivered_at"),
        _time("terminal_at"),
        *_of_tenant(prefix),
        _own(prefix, "installation_id", _INSTALLATIONS, "installation"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "capability_binding_id"],
            [f"{_SCHEMA}.{_BINDINGS}.tenant_id", f"{_SCHEMA}.{_BINDINGS}.id"],
            name=f"fk_{prefix}_binding",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "installation_id",
            "idempotency_key",
            name="uq_tenant_deliveries_installation_key",
        ),
        sa.CheckConstraint(
            "state IN ('pending', 'in_flight', 'delivered', 'retryable', "
            "'reconciliation_required', 'dead_letter')",
            name="ck_tenant_deliveries_state",
        ),
        sa.CheckConstraint("attempt_count >= 0", name="ck_tenant_deliveries_attempts"),
        sa.CheckConstraint(
            "provider_status_code IS NULL OR provider_status_code BETWEEN 100 AND 599",
            name="ck_tenant_deliveries_provider_status",
        ),
        schema=_SCHEMA,
    )
    _index("ix_tenant_deliveries_state_next", _DELIVERIES, "state", "next_attempt_at")


def _checkpoints() -> None:
    prefix = "tenant_checkpoints"
    op.create_table(
        _CHECKPOINTS,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("capability_binding_id", sa.Uuid(), nullable=False),
        _text("job_key", 160),
        _count("version", "1"),
        _json("cursor_json"),
        _time("advanced_at"),
        _now("created_at"),
        _count("attempt_count"),
        _now("next_attempt_at"),
        _time("last_attempt_at"),
        _time("last_success_at"),
        _time("last_failure_at"),
        _text("last_failure_code", 40, null=True),
        *_of_tenant(prefix),
        _own(prefix, "capability_binding_id", _BINDINGS, "binding"),
        sa.UniqueConstraint(
            "tenant_id",
            "capability_binding_id",
            "job_key",
            name="uq_tenant_checkpoints_binding_job",
        ),
        sa.CheckConstraint("version >= 1", name="ck_tenant_checkpoints_version"),
        sa.CheckConstraint(
            "attempt_count >= 0", name="ck_tenant_checkpoints_attempt_count"
        ),
        sa.CheckConstraint(
            "(last_failure_code IS NULL) = (last_failure_at IS NULL)",
            name="ck_tenant_checkpoints_failure_pairing",
        ),
        schema=_SCHEMA,
    )
    _index("ix_tenant_checkpoints_due", _CHECKPOINTS, "next_attempt_at", "id")


def _failures() -> None:
    op.create_table(
        _FAILURES,
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("checkpoint_id", sa.Uuid(), nullable=False),
        _count("attempt_number", "1"),
        _count("checkpoint_version", "1"),
        _text("failure_code", 40),
        _text("connector_exception", 120, null=True),
        _count("retry_in_seconds"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        _now("observed_at"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_tenant_poll_failures_tenant",
        ),
        _own("tenant_poll_failures", "checkpoint_id", _CHECKPOINTS, "checkpoint"),
        sa.CheckConstraint(
            "failure_code IN ('checkpoint_unavailable', 'cursor_invalid', "
            "'handler_unavailable', 'secrets_unavailable', 'contract_violated', "
            "'connector_raised', 'checkpoint_conflict', 'settlement_failed')",
            name="ck_tenant_poll_failures_code",
        ),
        sa.CheckConstraint(
            "attempt_number >= 1", name="ck_tenant_poll_failures_attempt"
        ),
        sa.CheckConstraint(
            "retry_in_seconds >= 0", name="ck_tenant_poll_failures_retry_in"
        ),
        sa.CheckConstraint(
            "checkpoint_version >= 1", name="ck_tenant_poll_failures_version"
        ),
        schema=_SCHEMA,
    )
    _index(
        "ix_tenant_poll_failures_checkpoint_recent",
        _FAILURES,
        "checkpoint_id",
        "observed_at",
        "id",
    )


def _held_calls() -> None:
    prefix = "tenant_held_calls"
    op.create_table(
        _HELD,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("capability_binding_id", sa.Uuid(), nullable=False),
        sa.Column("sealed_value", sa.Text(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        *_of_tenant(prefix),
        _own(prefix, "installation_id", _INSTALLATIONS, "installation"),
        _own(prefix, "capability_binding_id", _BINDINGS, "binding"),
        sa.CheckConstraint(
            "sealed_value LIKE 'sealed:v1:%'", name="ck_tenant_held_calls_sealed"
        ),
        schema=_SCHEMA,
    )
    _index("ix_tenant_held_calls_binding", _HELD, "capability_binding_id")
    _index("ix_tenant_held_calls_received", _HELD, "received_at")
    op.execute(
        "CREATE TRIGGER app_key_guard BEFORE INSERT OR UPDATE ON "
        "mod_intg.tenant_held_calls "
        "FOR EACH ROW EXECUTE FUNCTION public.app_key_guard('sealed_value');"
    )


def _operations() -> None:
    prefix = "tenant_operations"
    op.create_table(
        _OPERATIONS,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("capability_binding_id", sa.Uuid(), nullable=False),
        _text("capability_id", 160),
        _text("command_id", 240),
        _text("plan_hash", 64),
        _state("planned"),
        _time("plan_validated_at"),
        _count("plan_attempt_count"),
        _time("leased_until"),
        _time("next_attempt_at"),
        _time("cancel_requested_at"),
        _text("cancel_reason", 240, null=True),
        _text("correlation_id", 120, null=True),
        _text("error_code", 120, null=True),
        _now("created_at"),
        _time("finished_at"),
        *_of_tenant(prefix),
        _own(prefix, "installation_id", _INSTALLATIONS, "installation"),
        _own(prefix, "capability_binding_id", _BINDINGS, "binding"),
        sa.UniqueConstraint(
            "tenant_id",
            "installation_id",
            "command_id",
            name="uq_tenant_operations_command",
        ),
        sa.CheckConstraint(
            "state IN ('planned', 'applying', 'succeeded', 'failed', "
            "'cancelled', 'reconciliation_required')",
            name="ck_tenant_operations_state",
        ),
        sa.CheckConstraint(
            "length(plan_hash) = 64", name="ck_tenant_operations_plan_hash_len"
        ),
        sa.CheckConstraint(
            "plan_hash ~ '^[0-9a-f]{64}$'", name="ck_tenant_operations_plan_hash"
        ),
        sa.CheckConstraint(
            "plan_attempt_count >= 0", name="ck_tenant_operations_attempts"
        ),
        schema=_SCHEMA,
    )
    _index("ix_tenant_operations_state_next", _OPERATIONS, "state", "next_attempt_at")


def _steps() -> None:
    prefix = "tenant_steps"
    op.create_table(
        _STEPS,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("operation_id", sa.Uuid(), nullable=False),
        sa.Column("step_index", sa.Integer(), nullable=False),
        _text("step_key", 160),
        _text("endpoint_code", 160),
        sa.Column("depends_on_json", _JSON, nullable=False),
        sa.Column("input_json", _JSON, nullable=False),
        _text("idempotency_key", 500),
        _state("pending"),
        sa.Column("next_action", sa.String(16), nullable=False, server_default="apply"),
        _count("attempt_count"),
        _time("leased_until"),
        _time("next_attempt_at"),
        _text("provider_operation_ref", 500, null=True),
        _json("evidence_json"),
        _text("error_code", 120, null=True),
        _now("created_at"),
        _time("finished_at"),
        *_of_tenant(prefix),
        _own(prefix, "operation_id", _OPERATIONS, "operation"),
        sa.UniqueConstraint(
            "tenant_id",
            "operation_id",
            "step_key",
            name="uq_tenant_steps_operation_key",
        ),
        sa.CheckConstraint(
            "state IN ('pending', 'in_flight', 'succeeded', 'observing', "
            "'retryable', 'terminal', 'ambiguous', 'cancelled', "
            "'reconciliation_required')",
            name="ck_tenant_steps_state",
        ),
        sa.CheckConstraint(
            "next_action IN ('apply', 'observe', 'cancel')",
            name="ck_tenant_steps_next_action",
        ),
        sa.CheckConstraint("attempt_count >= 0", name="ck_tenant_steps_attempts"),
        sa.CheckConstraint("step_index >= 0", name="ck_tenant_steps_index"),
        schema=_SCHEMA,
    )
    _index("ix_tenant_steps_due", _STEPS, "operation_id", "state", "next_attempt_at")


def _step_secrets() -> None:
    prefix = "tenant_step_secrets"
    op.create_table(
        _STEP_SECRETS,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("operation_id", sa.Uuid(), nullable=False),
        sa.Column("step_id", sa.Uuid(), nullable=False),
        _text("step_key", 160),
        _text("name", 64),
        sa.Column("config_revision_id", sa.Uuid(), nullable=True),
        sa.Column("sealed_value", sa.Text(), nullable=False),
        _now("created_at"),
        *_of_tenant(prefix),
        _own(prefix, "operation_id", _OPERATIONS, "operation"),
        _own(prefix, "step_id", _STEPS, "step"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "config_revision_id"],
            [f"{_SCHEMA}.{_REVISIONS}.tenant_id", f"{_SCHEMA}.{_REVISIONS}.id"],
            name=f"fk_{prefix}_revision",
        ),
        sa.UniqueConstraint(
            "tenant_id", "step_id", "name", name="uq_tenant_step_secrets_name"
        ),
        sa.CheckConstraint(
            "sealed_value LIKE 'sealed:v1:%'", name="ck_tenant_step_secrets_sealed"
        ),
        schema=_SCHEMA,
    )
    _index("ix_tenant_step_secrets_operation", _STEP_SECRETS, "operation_id")
    op.execute(
        "CREATE TRIGGER app_key_guard BEFORE INSERT OR UPDATE ON "
        "mod_intg.tenant_provision_step_secrets "
        "FOR EACH ROW EXECUTE FUNCTION public.app_key_guard('sealed_value');"
    )


def _holds(table: str, prefix: str, column: str, own: list[sa.Constraint]) -> None:
    op.create_table(
        table,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(column, sa.Uuid(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        _text("policy_owner", 160),
        _text("placed_by", 160),
        _now("placed_at"),
        _time("released_at"),
        _text("released_by", 160, null=True),
        sa.Column("release_reason", sa.Text(), nullable=True),
        *_of_tenant(prefix),
        *own,
        schema=_SCHEMA,
    )
    op.create_index(
        f"uq_{prefix}_active",
        table,
        [column],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("released_at IS NULL"),
    )
    _index(f"ix_{prefix}_released", table, "released_at")


def _legal_holds() -> None:
    # A receipt's hold outlives the receipt once released, so no foreign key:
    # the two rules the platform's triggers keep are kept here as well.
    _holds("tenant_receipt_legal_holds", "tenant_receipt_holds", "receipt_id", [])
    _holds(
        "tenant_delivery_legal_holds",
        "tenant_delivery_holds",
        "delivery_id",
        [_own("tenant_delivery_holds", "delivery_id", _DELIVERIES, "delivery")],
    )
    op.execute(
        """
        CREATE FUNCTION mod_intg.require_tenant_receipt_for_legal_hold()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            -- The lock makes a change or removal running at the same time
            -- wait, and then see this hold.
            PERFORM 1 FROM mod_intg.tenant_inbox_receipts
            WHERE tenant_id = NEW.tenant_id AND id = NEW.receipt_id
            FOR SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'receipt_legal_hold_requires_live_receipt'
                    USING ERRCODE = 'foreign_key_violation';
            END IF;
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        "CREATE TRIGGER trg_tenant_receipt_hold_requires_receipt "
        "BEFORE INSERT OR UPDATE OF receipt_id, tenant_id, released_at "
        "ON mod_intg.tenant_receipt_legal_holds FOR EACH ROW "
        "EXECUTE FUNCTION mod_intg.require_tenant_receipt_for_legal_hold();"
    )
    op.execute(
        """
        CREATE FUNCTION mod_intg.require_tenant_delivery_for_legal_hold()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            -- That it exists is the foreign key's rule; this takes the lock.
            PERFORM 1 FROM mod_intg.tenant_delivery_attempts
            WHERE tenant_id = NEW.tenant_id AND id = NEW.delivery_id
            FOR SHARE;
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        "CREATE TRIGGER trg_tenant_delivery_hold_locks_delivery "
        "BEFORE INSERT OR UPDATE OF delivery_id, tenant_id, released_at "
        "ON mod_intg.tenant_delivery_legal_holds FOR EACH ROW "
        "EXECUTE FUNCTION mod_intg.require_tenant_delivery_for_legal_hold();"
    )
    op.execute(
        """
        CREATE FUNCTION mod_intg.refuse_held_tenant_receipt_delete()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM mod_intg.tenant_receipt_legal_holds
                WHERE tenant_id = OLD.tenant_id AND receipt_id = OLD.id
                  AND released_at IS NULL
            ) THEN
                RAISE EXCEPTION 'active_legal_hold_refuses_receipt_delete'
                    USING ERRCODE = 'foreign_key_violation';
            END IF;
            RETURN OLD;
        END;
        $$;
        """
    )
    op.execute(
        "CREATE TRIGGER trg_held_tenant_receipt_delete "
        "BEFORE DELETE ON mod_intg.tenant_inbox_receipts FOR EACH ROW "
        "EXECUTE FUNCTION mod_intg.refuse_held_tenant_receipt_delete();"
    )
    for function in _HOLD_FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC;")


def upgrade() -> None:
    _receipts()
    _deliveries()
    _checkpoints()
    _failures()
    _held_calls()
    _operations()
    _steps()
    _step_secrets()
    _legal_holds()
    _content_rules()
    op.execute(f"GRANT EXECUTE ON FUNCTION {_SNAPSHOT_CHECK} TO app_user;")
    for table in _TABLES:
        op.execute(f"ALTER TABLE {_SCHEMA}.{table} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {_SCHEMA}.{table} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"""
            CREATE POLICY {table}_tenant_isolation ON {_SCHEMA}.{table}
                USING (tenant_id = public.app_current_tenant_id())
                WITH CHECK (tenant_id = public.app_current_tenant_id());
            """
        )
        op.execute(f"REVOKE ALL ON {_SCHEMA}.{table} FROM PUBLIC;")
        op.execute(f"REVOKE ALL ON {_SCHEMA}.{table} FROM platform_api;")
        op.execute(f"REVOKE ALL ON {_SCHEMA}.{table} FROM app_user;")
        rights = ["SELECT", "INSERT"]
        if table in _WORKING:
            rights.append(f"UPDATE ({_WORKING[table]})")
        if table in _REMOVED:
            rights.append("DELETE")
        op.execute(f"GRANT {', '.join(rights)} ON {_SCHEMA}.{table} TO app_user;")
        op.execute(
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_SCHEMA}.{table} TO app_admin;"
        )
    # Only a finished, blanked and old receipt can be removed: what still waits
    # cannot vanish, and a sender repeating an event still finds it.
    op.execute(
        f"CREATE POLICY {_RECEIPTS}_only_finished_go ON {_SCHEMA}.{_RECEIPTS} "
        "AS RESTRICTIVE FOR DELETE USING (state = 'processed' "
        f"AND COALESCE(jsonb_typeof(payload_json->'{_MARK}') = 'object', false) "
        f"AND received_at < now() - interval '{_REMOVE_AFTER}');"
    )


def _refuse_while_filled() -> None:
    """Dropping these tables would lose an organisation's work for good.

    Row security is forced, so it is lifted first: otherwise a login without
    BYPASSRLS would see the tables as empty. A refusal undoes that too.
    """
    op.execute(
        """
        DO $$
        DECLARE
            name text;
            found boolean;
            filled text[] := '{}';
        BEGIN
            FOREACH name IN ARRAY ARRAY[
                'tenant_inbox_receipts',
                'tenant_delivery_attempts',
                'tenant_polling_checkpoints',
                'tenant_polling_attempt_failures',
                'tenant_held_calls',
                'tenant_provision_operations',
                'tenant_provision_step_attempts',
                'tenant_provision_step_secrets',
                'tenant_receipt_legal_holds',
                'tenant_delivery_legal_holds'
            ] LOOP
                EXECUTE 'ALTER TABLE mod_intg.' || quote_ident(name)
                    || ' NO FORCE ROW LEVEL SECURITY';
                EXECUTE 'SELECT EXISTS (SELECT 1 FROM mod_intg.'
                    || quote_ident(name) || ')' INTO found;
                IF found THEN
                    filled := filled || name;
                END IF;
            END LOOP;
            IF cardinality(filled) > 0 THEN
                RAISE EXCEPTION 'ig_0024 downgrade refuses while organisation '
                    'rows exist in: %', array_to_string(filled, ', ');
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    _refuse_while_filled()
    for table in reversed(_TABLES):
        op.drop_table(table, schema=_SCHEMA)
    for function in _HOLD_FUNCTIONS:
        op.execute(f"DROP FUNCTION {function};")
    for function in _CONTENT_FUNCTIONS:
        op.execute(f"DROP FUNCTION {_SCHEMA}.{function}();")
    op.execute(f"REVOKE EXECUTE ON FUNCTION {_SNAPSHOT_CHECK} FROM app_user;")
