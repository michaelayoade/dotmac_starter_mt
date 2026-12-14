"""Opening guards parse large evidence once per trigger invocation (S1, S2).

Defect (billing 0.1.0a16): ``opening_import_receipts.evidence`` and
``opening_windows.evidence`` are ``json`` columns that hold the whole window
manifest (tens of MB at production scale). The guards below re-cast the same
value with ``::jsonb`` once per check (``admit_opening_receipt`` has 64 casts),
and PL/pgSQL keeps every intermediate parse alive until the statement ends, so
one receipt INSERT needed several GB. Every window touch also ran
``to_jsonb(NEW)`` / ``to_jsonb(OLD)`` over the whole evidence.

S1. Each function below is replaced by a body that is identical except tha
``<record>.evidence::jsonb`` is assigned ONCE to a local ``ev_<record>`` variable
(right after the record exists) and every former cast reads that variable. No
check is added, removed, reordered or weakened. The one observable difference:
a cast error (a ``json`` value that is not valid ``jsonb``, for example a
``\\u0000`` escape) can now surface at the assignment instead of inside a
later term of the same predicate; it is an error either way.

S2. The window UPDATE guard compared ``to_jsonb(NEW) - 'generation'`` with
``to_jsonb(OLD) - 'generation'``. It now compares every column excep
``generation`` explicitly, and the evidence by its exact text (``json`` is
stored as text, so this is a byte comparison with no jsonb parse and no
rewrite). The binding is therefore at least as strict as before. A test pins
that the explicit list covers every column of the table.

The seal and hold-admission path is covered too (review H1):
``guard_[platform_]opening_hold_admission`` parses the window evidence once
(a MATERIALIZED CTE, so the planner cannot re-inline the cast), and both
``opening_closure_defects`` overloads parse each import receipt's evidence once
per row (``CROSS JOIN LATERAL (SELECT r.evidence::jsonb OFFSET 0)``) instead of
four times. The overloads are called by the seal guard for every admitted
account. Predicates, joins and filters are unchanged.

Commit-time cost (Michael: the apply must fit an overnight window): the deferred
row triggers ``check_[platform_]opening_account`` and ``check_[platform_]opening_posting``
used to run the full check, which parses the 23 MB receipt evidence, once per inserted
row at COMMIT. They now only ENQUEUE (transaction, kind, group) into
``opening_check_queue`` / ``platform_opening_check_queue`` (``ON CONFLICT DO NOTHING``),
and one DEFERRABLE INITIALLY DEFERRED constraint trigger on the queue runs the full,
unchanged check (``run_[platform_]opening_account_check`` /
``run_[platform_]opening_posting_check``) once per group at COMMIT. The queue entry is
deleted as the check starts, so ``SET CONSTRAINTS IMMEDIATE`` followed by more writes
enqueues and checks again. The queue has no grant for PUBLIC, ``app_user`` or
``platform_api`` and is written and drained only by SECURITY DEFINER trigger functions
with ``search_path = pg_catalog, pg_temp`` (``pg_temp`` last: PostgreSQL otherwise
searches the caller's temporary schema FIRST for type and relation names, which let a
caller hijack ``uuid`` with a temporary domain and run its own code as the owner), and
EXECUTE on all eight functions is revoked from PUBLIC (the owner-created triggers keep
firing; nobody else can attach them). The one INVOKER function every run function calls,
``opening_[platform_]invoice_room_at``, is pinned the same way with ALTER FUNCTION
(its body is untouched and EXECUTE stays): it declares ``record`` variables, and
``record`` (unlike ``numeric`` or ``bigint``) is not a grammar keyword, so a caller's
temporary ``record`` domain would otherwise be captured when a definer runs the
function. No GUC, counter or other caller-writable state
decides whether a check runs. (An earlier draft memoised on transaction-local write counters
and a custom GUC; the caller could forge that token, so it was removed.) Every refusal
predicate in the full check is byte-identical; only where the group id comes from
changed. The row triggers are plain AFTER INSERT row triggers (not deferred) except on
``documents`` and ``opening_historical_discharge_claims``, whose group is only
derivable at COMMIT; enqueueing at statement time puts the queue's deferred event at
the position the first per-row check used to have, so the order in which independent
deferred refusals are raised is unchanged.

Out of scope (decided by Michael): receipts still embed the full manifest and
no DB-side check is weakened or removed. Not touched: any function whose
``evidence`` is a single small per-row value.

Fix-forward only; there is no downgrade (custody cannot be reopened).
"""

from __future__ import annotations

# Identifiers are closed Billing plane/table literals.
# ruff: noqa: S608, E501
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from sqlalchemy.engine import Connection

from alembic import op

revision = "bi_0023_opening_parse_once"
down_revision = "bi_0022_posting_projection"
branch_labels = None
depends_on = None

_ADMIT_OPENING_RECEIPT = r"""CREATE OR REPLACE FUNCTION mod_billing.admit_opening_receipt()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
    DECLARE account record; grp record; original record; ev_new jsonb; ev_original jsonb;
    BEGIN
      ev_new := NEW.evidence::jsonb;
      SELECT * INTO account FROM mod_billing.billing_accounts x WHERE x.id = NEW.billing_account_id AND x.tenant_id = NEW.tenant_id FOR UPDATE;
      SELECT * INTO grp FROM mod_billing.posting_groups x WHERE x.id = NEW.posting_group_id AND x.tenant_id = NEW.tenant_id;
      IF
        jsonb_typeof(ev_new) IS DISTINCT FROM 'object' OR (ev_new->'scope'->>'tenant_id') IS DISTINCT FROM NEW.tenant_id::text
        OR NEW.evidence_digest !~ '^[0-9a-f]{64}$'
        OR (ev_new->>'billing_account_id') IS DISTINCT FROM NEW.billing_account_id::text
        OR (ev_new->>'posting_group_id') IS DISTINCT FROM NEW.posting_group_id::text
        OR (ev_new->>'recorded_at')::timestamptz IS DISTINCT FROM NEW.recorded_at
        OR account.id IS NULL OR grp.id IS NULL OR grp.billing_account_id <> NEW.billing_account_id
        OR account.currency <> NEW.currency OR account.minor_units <> NEW.minor_units
        OR grp.currency <> NEW.currency OR grp.minor_units <> NEW.minor_units
        OR NEW.minor_units NOT BETWEEN 0 AND 6 OR grp.reverses_group_id IS NOT NULL

        OR NEW.total_residual::text IN ('NaN', 'Infinity', '-Infinity') OR (NEW.total_residual <= 0 AND NOT ((ev_new->'total_receivable'->>'amount')::numeric > 0))
        OR NEW.total_residual <> round(NEW.total_residual, NEW.minor_units)
        OR NEW.request_digest !~ '^[0-9a-f]{64}$' OR NEW.manifest_fingerprint !~ '^[0-9a-f]{64}$'
        OR trim(NEW.request_identity) = '' OR trim(NEW.migration_authority_ref) = ''
        OR grp.source_ref <> NEW.request_identity
        OR (ev_new->>'receipt_id') IS DISTINCT FROM NEW.id::text
        OR (ev_new->>'receipt_kind') IS DISTINCT FROM NEW.receipt_kind
        OR (ev_new->>'original_receipt_id') IS DISTINCT FROM NEW.original_receipt_id::text
        OR (ev_new->>'manifest_fingerprint') IS DISTINCT FROM NEW.manifest_fingerprint
        OR (ev_new->>'request_identity') IS DISTINCT FROM NEW.request_identity
        OR (ev_new->>'request_digest') IS DISTINCT FROM NEW.request_digest
        OR (ev_new->'total_residual'->>'amount')::numeric IS DISTINCT FROM NEW.total_residual
        OR (ev_new->'total_residual'->>'currency') IS DISTINCT FROM NEW.currency
        OR (ev_new->'total_residual'->>'minor_units')::integer IS DISTINCT FROM NEW.minor_units
        OR (ev_new->'partition'->>'account_id') IS DISTINCT FROM NEW.billing_account_id::text
        OR (ev_new->'partition'->>'currency') IS DISTINCT FROM NEW.currency
        OR (ev_new->'partition'->>'precision')::integer IS DISTINCT FROM NEW.minor_units
        OR (ev_new->'target'->>'expected_position_fingerprint') IS DISTINCT FROM NEW.expected_target_fingerprint
        OR (ev_new->'target'->>'posting_watermark') IS DISTINCT FROM NEW.expected_target_watermark
        OR (ev_new->'target'->>'account_id') IS DISTINCT FROM NEW.billing_account_id::text
        OR (ev_new->'target'->>'currency') IS DISTINCT FROM NEW.currency
        OR (ev_new->'target'->>'precision')::integer IS DISTINCT FROM NEW.minor_units
        OR (ev_new->'target'->'scope') IS DISTINCT FROM ev_new->'scope'
        OR (ev_new->'manifest'->'scope') IS DISTINCT FROM ev_new->'scope'
        OR (ev_new->'verification'->'scope') IS DISTINCT FROM ev_new->'scope'
        OR (ev_new->'verification'->>'command_digest') IS DISTINCT FROM NEW.request_digest
        OR (ev_new->'verification'->>'migration_authority_ref') IS DISTINCT FROM NEW.migration_authority_ref
        OR nullif(trim(ev_new->'verification'->>'migration_authority_proof_ref'), '') IS NULL
        OR (ev_new->>'occurred_at')::timestamptz IS DISTINCT FROM grp.occurred_at
        OR jsonb_typeof(ev_new->'lot_ids') IS DISTINCT FROM 'array'
      THEN RAISE EXCEPTION 'invalid immutable opening receipt envelope' USING ERRCODE = 'check_violation'; END IF;
      IF NEW.receipt_kind = 'import' THEN
        IF NEW.original_receipt_id IS NOT NULL OR grp.group_kind <> (CASE WHEN ev_new ? 'total_receivable' THEN 'opening_account_imported' ELSE 'opening_cash_imported' END)
          OR grp.source_version <> 1 OR NEW.expected_target_watermark <> 'none'
          OR EXISTS (SELECT 1 FROM mod_billing.posting_groups x WHERE x.billing_account_id = NEW.billing_account_id AND x.id <> NEW.posting_group_id AND x.tenant_id = NEW.tenant_id)
          OR EXISTS (SELECT 1 FROM mod_billing.confirmed_settlements x WHERE x.billing_account_id = NEW.billing_account_id AND x.tenant_id = NEW.tenant_id)
          OR EXISTS (SELECT 1 FROM mod_billing.rated_obligations x WHERE x.billing_account_id = NEW.billing_account_id AND x.tenant_id = NEW.tenant_id)
          OR EXISTS (SELECT 1 FROM mod_billing.documents x WHERE x.billing_account_id = NEW.billing_account_id AND (NOT (ev_new ? 'total_receivable') OR x.authoring_mode <> 'imported_open_item') AND x.tenant_id = NEW.tenant_id)
          OR EXISTS (SELECT 1 FROM mod_billing.opening_import_receipts x WHERE x.billing_account_id = NEW.billing_account_id AND x.tenant_id = NEW.tenant_id)
          OR (ev_new->'verification'->>'operation') IS DISTINCT FROM (CASE WHEN ev_new ? 'total_receivable' THEN 'billing.opening.import.v2' ELSE 'billing.opening.import.v1' END)
          OR (ev_new->'verification'->>'manifest_fingerprint') IS DISTINCT FROM NEW.manifest_fingerprint
          OR (ev_new->'verification'->'partition') IS DISTINCT FROM ev_new->'partition'
          OR (ev_new->'verification'->'target') IS DISTINCT FROM ev_new->'target'
          OR (ev_new->'verification'->>'installation_id') IS DISTINCT FROM (ev_new->'manifest'->'capture'->>'installation_id')
          OR (ev_new->'verification'->>'source_authority_ref') IS DISTINCT FROM (ev_new->'manifest'->'capture'->>'source_authority_ref')
          OR nullif(trim(ev_new->'verification'->>'source_binding_proof_ref'), '') IS NULL
          OR nullif(trim(ev_new->'verification'->>'cash_lifecycle_proof_ref'), '') IS NULL
        THEN RAISE EXCEPTION 'opening import requires pristine target and exact import-qualified proof' USING ERRCODE = 'check_violation'; END IF;
      ELSIF NEW.receipt_kind = 'unwind' THEN
        SELECT * INTO original FROM mod_billing.opening_import_receipts x WHERE x.id = NEW.original_receipt_id AND x.tenant_id = NEW.tenant_id;
        ev_original := original.evidence::jsonb;
        IF original.id IS NULL OR original.id = NEW.id OR original.receipt_kind <> 'import'
          OR original.billing_account_id <> NEW.billing_account_id OR original.currency <> NEW.currency OR original.minor_units <> NEW.minor_units
          OR original.total_residual <> NEW.total_residual OR original.manifest_fingerprint <> NEW.manifest_fingerprint
          OR grp.group_kind <> (CASE WHEN ev_new ? 'total_receivable' THEN 'opening_account_import_reversed' ELSE 'opening_cash_import_reversed' END)
          OR ev_new->'lot_ids' IS DISTINCT FROM ev_original->'lot_ids'
          OR ev_new->'manifest' IS DISTINCT FROM ev_original->'manifest'
          OR ev_new->'target' IS DISTINCT FROM ev_original->'target'
          OR (ev_new->'verification'->>'operation') IS DISTINCT FROM (CASE WHEN ev_new ? 'total_receivable' THEN 'billing.opening.import.reverse.v2' ELSE 'billing.opening.import.reverse.v1' END)
          OR (ev_new->'verification'->>'receipt_id') IS DISTINCT FROM original.id::text
          OR (ev_new->'verification'->>'receipt_evidence_digest') IS DISTINCT FROM original.evidence_digest
          OR (ev_new->'verification'->>'original_posting_group_id') IS DISTINCT FROM original.posting_group_id::text
          OR (ev_new->'verification'->>'billing_account_id') IS DISTINCT FROM NEW.billing_account_id::text
          OR (ev_new->'verification'->>'currency') IS DISTINCT FROM NEW.currency
          OR (ev_new->'verification'->>'precision')::integer IS DISTINCT FROM NEW.minor_units
          OR EXISTS (SELECT 1 FROM mod_billing.opening_cash_lots x
              WHERE x.receipt_id = original.id AND x.tenant_id = NEW.tenant_id AND x.residual_amount <>
                (SELECT coalesce(sum(e.amount_delta), 0) FROM mod_billing.opening_cash_effects e WHERE e.lot_id = x.id AND e.tenant_id = x.tenant_id))
        THEN RAISE EXCEPTION 'opening unwind requires exact original and zero net dependent use' USING ERRCODE = 'check_violation'; END IF;
      ELSE RAISE EXCEPTION 'unsupported opening receipt kind' USING ERRCODE = 'check_violation'; END IF;
      RETURN NEW;
    END;
    $function$"""

_GUARD_OPENING_WINDOW = r"""CREATE OR REPLACE FUNCTION mod_billing.guard_opening_window()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog'
AS $function$
    DECLARE ev_new jsonb;
    BEGIN
      IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'opening custody is permanent' USING ERRCODE = '23514'; END IF;
      PERFORM mod_billing.check_opening_principal(NEW.principal_oid, NEW.principal_name);
      IF TG_OP = 'UPDATE' THEN
        IF NEW.id IS DISTINCT FROM OLD.id
          OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
          OR NEW.created_at IS DISTINCT FROM OLD.created_at
          OR NEW.epoch IS DISTINCT FROM OLD.epoch
          OR NEW.manifest_version IS DISTINCT FROM OLD.manifest_version
          OR NEW.manifest_fingerprint IS DISTINCT FROM OLD.manifest_fingerprint
          OR NEW.principal_name IS DISTINCT FROM OLD.principal_name
          OR NEW.principal_oid IS DISTINCT FROM OLD.principal_oid
          OR NEW.provision_authority_ref IS DISTINCT FROM OLD.provision_authority_ref
          OR NEW.evidence_digest IS DISTINCT FROM OLD.evidence_digest
          OR NEW.evidence::text IS DISTINCT FROM OLD.evidence::text
          OR NEW.generation <> OLD.generation + 1 OR current_user <> NEW.principal_name
          OR (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = current_user) <> NEW.principal_oid
        THEN RAISE EXCEPTION 'opening window binding is immutable' USING ERRCODE = '42501'; END IF;
      ELSE
        ev_new := NEW.evidence::jsonb;
        IF current_user <> 'app_admin' OR NEW.generation <> 0
          OR EXISTS (SELECT 1 FROM mod_billing.opening_import_receipts x WHERE x.receipt_kind = 'import' AND x.tenant_id = NEW.tenant_id)
          OR ev_new->'window'->'scope' IS DISTINCT FROM jsonb_build_object('tenant_id', NEW.tenant_id::text)
          OR ev_new->'window'->>'window_id' IS DISTINCT FROM NEW.id::text
          OR ev_new->'window'->>'epoch' IS DISTINCT FROM NEW.epoch::text
          OR (ev_new->'window'->>'manifest_version')::integer IS DISTINCT FROM NEW.manifest_version
          OR ev_new->'window'->>'manifest_fingerprint' IS DISTINCT FROM NEW.manifest_fingerprint
          OR ev_new->'window'->>'principal_name' IS DISTINCT FROM NEW.principal_name
          OR (ev_new->'window'->>'principal_oid')::bigint IS DISTINCT FROM NEW.principal_oid
          OR ev_new->'window'->>'provision_authority_ref' IS DISTINCT FROM NEW.provision_authority_ref
          OR nullif(trim(NEW.provision_authority_ref),'') IS NULL
          OR ev_new->'window'->>'dual_control' IS NULL
          OR ev_new->'window'->>'dual_control' NOT IN ('on','off')
          OR ev_new->'window'->'manifest'->'scope' IS DISTINCT FROM jsonb_build_object('tenant_id', NEW.tenant_id::text)
          OR jsonb_typeof(ev_new->'window'->'manifest'->'population') IS DISTINCT FROM 'array'
          OR jsonb_typeof(ev_new->'window'->'manifest'->'controls') IS DISTINCT FROM 'array'
          OR ev_new->'verification'->>'operation' IS DISTINCT FROM 'billing.opening.window.provision.v1'
          OR ev_new->'verification'->'scope' IS DISTINCT FROM jsonb_build_object('tenant_id', NEW.tenant_id::text)
          OR ev_new->'verification'->>'window_id' IS DISTINCT FROM NEW.id::text
          OR ev_new->'verification'->>'epoch' IS DISTINCT FROM NEW.epoch::text
          OR ev_new->'verification'->>'manifest_fingerprint' IS DISTINCT FROM NEW.manifest_fingerprint
          OR ev_new->'verification'->>'principal_name' IS DISTINCT FROM NEW.principal_name
          OR (ev_new->'verification'->>'principal_oid')::bigint IS DISTINCT FROM NEW.principal_oid
          OR ev_new->'verification'->>'authority_ref' IS DISTINCT FROM NEW.provision_authority_ref
          OR nullif(trim(ev_new->'verification'->>'complete_population_proof_ref'),'') IS NULL
          OR nullif(trim(ev_new->'verification'->>'authority_proof_ref'),'') IS NULL
        THEN RAISE EXCEPTION 'explicit migrator provision required; no historical bootstrap' USING ERRCODE = '42501'; END IF;
      END IF;
      RETURN NEW;
    END $function$"""

_CAPTURE_OPENING_ADMISSION = r"""CREATE OR REPLACE FUNCTION mod_billing.capture_opening_admission()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog'
AS $function$
    DECLARE bound record; ev_new jsonb;
    BEGIN
      IF NEW.receipt_kind <> 'import' THEN RETURN NEW; END IF;
      ev_new := NEW.evidence::jsonb;
      SELECT * INTO bound FROM mod_billing.opening_windows x WHERE true AND x.tenant_id = NEW.tenant_id;
      IF NEW.manifest_fingerprint <> bound.manifest_fingerprint
        OR bound.manifest_version <> (CASE WHEN ev_new ? 'total_receivable' THEN 2 ELSE 1 END)
        OR ev_new->'manifest' IS DISTINCT FROM bound.evidence::jsonb->'window'->'manifest'
      THEN RAISE EXCEPTION 'opening window binds one complete manifest' USING ERRCODE = '23514'; END IF;
      -- A sealed window's population is immutable: a held admission is audited in
      -- opening_hold_admissions, never added to the sealed population.
      IF EXISTS (SELECT 1 FROM mod_billing.opening_window_seals s WHERE s.window_id = bound.id) THEN RETURN NEW; END IF;
      INSERT INTO mod_billing.opening_window_admissions
        (id, tenant_id, window_id, receipt_id, billing_account_id, request_identity, request_digest, manifest_fingerprint)
        VALUES (NEW.id, NEW.tenant_id, bound.id, NEW.id, NEW.billing_account_id, NEW.request_identity, NEW.request_digest, NEW.manifest_fingerprint);
      RETURN NEW;
    END $function$"""

_ADMIT_OPENING_LOT = r"""CREATE OR REPLACE FUNCTION mod_billing.admit_opening_lot()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
    DECLARE account record; grp record; receipt record; source jsonb; source_sequence bigint; ev_receipt jsonb;
    BEGIN
      SELECT * INTO account FROM mod_billing.billing_accounts x WHERE x.id = NEW.billing_account_id AND x.tenant_id = NEW.tenant_id FOR UPDATE;
      SELECT * INTO grp FROM mod_billing.posting_groups x WHERE x.id = NEW.posting_group_id AND x.tenant_id = NEW.tenant_id;
      SELECT * INTO receipt FROM mod_billing.opening_import_receipts x WHERE x.id = NEW.receipt_id AND x.tenant_id = NEW.tenant_id;
      ev_receipt := receipt.evidence::jsonb;
      source := NEW.evidence::jsonb->'source';
      IF
        jsonb_typeof(NEW.evidence::jsonb) IS DISTINCT FROM 'object' OR (NEW.evidence::jsonb->'scope'->>'tenant_id') IS DISTINCT FROM NEW.tenant_id::text
        OR NEW.evidence_digest !~ '^[0-9a-f]{64}$'
        OR (NEW.evidence::jsonb->>'billing_account_id') IS DISTINCT FROM NEW.billing_account_id::text
        OR (NEW.evidence::jsonb->>'posting_group_id') IS DISTINCT FROM NEW.posting_group_id::text
        OR (NEW.evidence::jsonb->>'recorded_at')::timestamptz IS DISTINCT FROM NEW.recorded_at
        OR account.id IS NULL OR grp.id IS NULL OR grp.billing_account_id <> NEW.billing_account_id
        OR account.currency <> NEW.currency OR account.minor_units <> NEW.minor_units
        OR grp.currency <> NEW.currency OR grp.minor_units <> NEW.minor_units
        OR NEW.minor_units NOT BETWEEN 0 AND 6 OR grp.reverses_group_id IS NOT NULL
     OR receipt.id IS NULL OR receipt.receipt_kind <> 'import'
        OR receipt.billing_account_id <> NEW.billing_account_id OR receipt.posting_group_id <> NEW.posting_group_id
        OR receipt.currency <> NEW.currency OR receipt.minor_units <> NEW.minor_units
        OR grp.group_kind <> (CASE WHEN ev_receipt ? 'total_receivable' THEN 'opening_account_imported' ELSE 'opening_cash_imported' END) OR NEW.sequence < 1
        OR NEW.gross_amount::text IN ('NaN', 'Infinity', '-Infinity')
        OR NEW.historical_consumed::text IN ('NaN', 'Infinity', '-Infinity')
        OR NEW.residual_amount::text IN ('NaN', 'Infinity', '-Infinity')
        OR NEW.gross_amount < 0 OR NEW.historical_consumed < 0 OR NEW.residual_amount < 0
        OR NEW.gross_amount - NEW.historical_consumed <> NEW.residual_amount
        OR NEW.gross_amount <> round(NEW.gross_amount, NEW.minor_units)
        OR NEW.historical_consumed <> round(NEW.historical_consumed, NEW.minor_units)
        OR NEW.residual_amount <> round(NEW.residual_amount, NEW.minor_units)
        OR (NEW.evidence::jsonb->>'lot_id') IS DISTINCT FROM NEW.id::text
        OR (NEW.evidence::jsonb->>'receipt_id') IS DISTINCT FROM NEW.receipt_id::text
        OR (NEW.evidence::jsonb->>'sequence')::integer IS DISTINCT FROM NEW.sequence
        OR (source->>'source_system') IS DISTINCT FROM NEW.source_system
        OR (source->>'source_settlement_key') IS DISTINCT FROM NEW.source_settlement_key
        OR (source->'partition') IS DISTINCT FROM ev_receipt->'partition'
        OR (source->>'gross_minor')::numeric / power(10::numeric, NEW.minor_units) IS DISTINCT FROM NEW.gross_amount
        OR (source->>'residual_minor')::numeric / power(10::numeric, NEW.minor_units) IS DISTINCT FROM NEW.residual_amount
        OR (NEW.evidence::jsonb->'initial_amount'->>'amount')::numeric IS DISTINCT FROM NEW.residual_amount
        OR (NEW.evidence::jsonb->'initial_amount'->>'currency') IS DISTINCT FROM NEW.currency
        OR (NEW.evidence::jsonb->'initial_amount'->>'minor_units')::integer IS DISTINCT FROM NEW.minor_units
        OR nullif(trim(source->'confirmation'->>'owner'), '') IS NULL
        OR nullif(trim(source->'confirmation'->>'reference'), '') IS NULL
        OR nullif(trim(source->'confirmation'->>'version'), '') IS NULL
        OR nullif(trim(source->'confirmation'->>'evidence_digest'), '') IS NULL
        OR (source->'confirmation'->>'cash_amount_minor')::numeric / power(10::numeric, NEW.minor_units) IS DISTINCT FROM NEW.gross_amount
        OR (source->'confirmation'->>'currency') IS DISTINCT FROM NEW.currency
        OR (source->'confirmation'->>'precision')::integer IS DISTINCT FROM NEW.minor_units
        OR NOT EXISTS (SELECT 1 FROM jsonb_array_elements(ev_receipt->'manifest'->'cash_lots') e WHERE e = source)
        OR (SELECT coalesce(sum((e->>'amount_minor')::numeric), 0) / power(10::numeric, NEW.minor_units)
            FROM jsonb_array_elements(source->'consumptions') e) IS DISTINCT FROM NEW.historical_consumed
        OR EXISTS (SELECT 1 FROM jsonb_array_elements(source->'consumptions') e
            WHERE e->>'kind' NOT IN ('allocation', 'refund', 'reservation')
              OR nullif(trim(e->>'ledger_ref'), '') IS NULL OR nullif(trim(e->>'target_ref'), '') IS NULL
              OR e->>'reverses_ref' IS NOT NULL OR (e->>'amount_minor')::numeric < 0)
      THEN RAISE EXCEPTION 'invalid exact opening lot evidence' USING ERRCODE = 'check_violation'; END IF;
      SELECT position INTO source_sequence FROM (
          SELECT e.value, row_number() OVER (ORDER BY e.ordinality) AS position
          FROM jsonb_array_elements(ev_receipt->'manifest'->'cash_lots') WITH ORDINALITY e(value, ordinality)
          WHERE e.value->'partition' = ev_receipt->'partition'
      ) ordered WHERE value = source;
      IF source_sequence IS DISTINCT FROM NEW.sequence THEN
        RAISE EXCEPTION 'opening lot must preserve selected source order' USING ERRCODE = 'check_violation';
      END IF;
      RETURN NEW;
    END;
    $function$"""

_ADMIT_RECEIVABLE_BASIS = r"""CREATE OR REPLACE FUNCTION mod_billing.admit_receivable_basis()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
    DECLARE basis record; doc record; receipt record; grp record; original jsonb; source jsonb; discharged numeric; scale numeric; ev_receipt jsonb;
    BEGIN
      PERFORM 1 FROM mod_billing.billing_accounts x WHERE x.id = NEW.billing_account_id AND x.tenant_id = NEW.tenant_id FOR UPDATE;
      SELECT * INTO doc FROM mod_billing.documents x WHERE x.id = NEW.document_id AND x.tenant_id = NEW.tenant_id;
      SELECT * INTO receipt FROM mod_billing.opening_import_receipts x WHERE x.id = NEW.receipt_id AND x.tenant_id = NEW.tenant_id;
      ev_receipt := receipt.evidence::jsonb;
      SELECT * INTO grp FROM mod_billing.posting_groups x WHERE x.id = NEW.posting_group_id AND x.tenant_id = NEW.tenant_id;
      source := NEW.evidence::jsonb->'source'; original := source->'original'; scale := power(10::numeric, NEW.minor_units);
      SELECT coalesce(sum((e->>'amount_minor')::numeric),0) / scale INTO discharged FROM jsonb_array_elements(source->'historical_discharges') e;
      IF doc.id IS NULL OR receipt.id IS NULL OR grp.id IS NULL OR receipt.receipt_kind <> 'import'
        OR grp.group_kind <> 'opening_account_imported' OR grp.source_version <> NEW.source_version
        OR receipt.posting_group_id <> grp.id OR receipt.billing_account_id <> NEW.billing_account_id
        OR NEW.source_version <> 1 OR NEW.sequence < 1 OR NEW.minor_units NOT BETWEEN 0 AND 6
        OR NEW.initial_receivable::text IN ('NaN','Infinity','-Infinity') OR NEW.initial_receivable <= 0
        OR NEW.initial_receivable <> round(NEW.initial_receivable, NEW.minor_units)
        OR NEW.evidence_digest !~ '^[0-9a-f]{64}$'
        OR NEW.evidence::jsonb->'scope' IS DISTINCT FROM jsonb_build_object('tenant_id', NEW.tenant_id::text)
        OR NEW.evidence::jsonb->>'basis_id' IS DISTINCT FROM NEW.id::text
        OR NEW.evidence::jsonb->>'receipt_id' IS DISTINCT FROM NEW.receipt_id::text
        OR NEW.evidence::jsonb->>'document_id' IS DISTINCT FROM NEW.document_id::text
        OR NEW.evidence::jsonb->>'billing_account_id' IS DISTINCT FROM NEW.billing_account_id::text
        OR NEW.evidence::jsonb->>'posting_group_id' IS DISTINCT FROM NEW.posting_group_id::text
        OR (NEW.evidence::jsonb->>'source_version')::bigint IS DISTINCT FROM NEW.source_version
        OR (NEW.evidence::jsonb->>'sequence')::integer IS DISTINCT FROM NEW.sequence
        OR NEW.evidence::jsonb->>'installation_id' IS DISTINCT FROM NEW.installation_id
        OR NEW.evidence::jsonb->>'source_system' IS DISTINCT FROM NEW.source_system
        OR NEW.evidence::jsonb->>'source_invoice_key' IS DISTINCT FROM NEW.source_invoice_key
        OR (NEW.evidence::jsonb->>'recorded_at')::timestamptz IS DISTINCT FROM NEW.recorded_at
        OR NEW.evidence::jsonb->>'manifest_fingerprint' IS DISTINCT FROM receipt.manifest_fingerprint
        OR (NEW.evidence::jsonb->'initial_receivable'->>'amount')::numeric IS DISTINCT FROM NEW.initial_receivable
        OR NEW.evidence::jsonb->'initial_receivable'->>'currency' IS DISTINCT FROM NEW.currency
        OR (NEW.evidence::jsonb->'initial_receivable'->>'minor_units')::integer IS DISTINCT FROM NEW.minor_units
        OR NEW.installation_id IS DISTINCT FROM ev_receipt->'manifest'->'capture'->>'installation_id'
        OR NEW.source_system IS DISTINCT FROM ev_receipt->'manifest'->'capture'->>'source_system'
        OR source->>'source_invoice_key' IS DISTINCT FROM NEW.source_invoice_key
        OR source->'partition' IS DISTINCT FROM ev_receipt->'partition'
        OR (source->>'residual_minor')::numeric / scale IS DISTINCT FROM NEW.initial_receivable
        OR original IS NULL OR jsonb_typeof(original) <> 'object'
        OR original->>'document_number' IS DISTINCT FROM doc.document_number
        OR (original->>'issued_at')::timestamptz IS DISTINCT FROM doc.issued_at
        OR (original->'grand_total'->>'amount')::numeric IS DISTINCT FROM doc.grand_total
        OR (original->'subtotal'->>'amount')::numeric IS DISTINCT FROM doc.subtotal
        OR (original->'tax_total'->>'amount')::numeric IS DISTINCT FROM doc.tax_total
        OR doc.subtotal + doc.tax_total <> doc.grand_total OR discharged < 0
        OR doc.grand_total - discharged <> NEW.initial_receivable
        OR doc.authoring_mode <> 'imported_open_item' OR doc.obligation_id IS NOT NULL
        OR doc.document_kind <> 'invoice' OR doc.issued_at IS NULL OR doc.credits_document_id IS NOT NULL
        OR doc.billing_account_id <> NEW.billing_account_id OR doc.currency <> NEW.currency OR doc.minor_units <> NEW.minor_units
        OR (ev_receipt->'basis_ids'->>(NEW.sequence-1)) IS DISTINCT FROM NEW.id::text
        OR NOT EXISTS (SELECT 1 FROM jsonb_array_elements(ev_receipt->'manifest'->'receivables') e WHERE e = source)
      THEN RAISE EXCEPTION 'opening receivable requires complete immutable original and exact residual basis' USING ERRCODE = 'check_violation'; END IF;
      RETURN NEW;
    END;
    $function$"""

_CHECK_OPENING_ACCOUNT = r"""CREATE OR REPLACE FUNCTION mod_billing.check_opening_account()
 RETURNS trigger
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO pg_catalog, pg_temp
AS $function$
    DECLARE v_group_id uuid;
    BEGIN
      IF TG_TABLE_NAME = 'posting_groups' THEN v_group_id := NEW.id;
      ELSIF TG_TABLE_NAME = 'opening_historical_discharge_claims' THEN
        SELECT x.posting_group_id INTO v_group_id FROM mod_billing.opening_receivable_bases x WHERE x.id = NEW.basis_id AND x.tenant_id = NEW.tenant_id;
      ELSIF TG_TABLE_NAME = 'documents' THEN
        IF NEW.authoring_mode = 'imported_open_item' THEN
          SELECT x.posting_group_id INTO v_group_id FROM mod_billing.opening_receivable_bases x WHERE x.document_id = NEW.id AND x.tenant_id = NEW.tenant_id;
          IF v_group_id IS NULL THEN RAISE EXCEPTION 'imported document has no immutable opening basis' USING ERRCODE = 'check_violation'; END IF;
        ELSIF NEW.document_kind = 'credit_note' THEN
          SELECT x.id INTO v_group_id FROM mod_billing.posting_groups x WHERE x.source_ref = 'credit_note:' || NEW.id::text AND x.tenant_id = NEW.tenant_id;
        ELSE RETURN NEW; END IF;
      ELSIF TG_TABLE_NAME = 'invoice_document_facts' THEN
        RETURN NEW;
      ELSE v_group_id := NEW.posting_group_id; END IF;
      IF v_group_id IS NULL THEN RETURN NEW; END IF;
      -- Queue one commit-time check per (transaction, group); the queue is private
      -- to this definer, so no caller can add, hide or alter an entry.
      INSERT INTO mod_billing.opening_check_queue (txid, tenant_id, kind, group_id)
        VALUES (pg_current_xact_id()::text::bigint, NEW.tenant_id, 'account', v_group_id)
        ON CONFLICT DO NOTHING;
      RETURN NEW;
    END;
    $function$"""

_CHECK_OPENING_POSTING = r"""CREATE OR REPLACE FUNCTION mod_billing.check_opening_posting()
 RETURNS trigger
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO pg_catalog, pg_temp
AS $function$
    DECLARE group_id uuid;
    BEGIN
      IF TG_TABLE_NAME = 'posting_groups' THEN group_id := NEW.id;
      ELSE group_id := NEW.posting_group_id; END IF;
      -- Queue one commit-time check per (transaction, group); the queue is private
      -- to this definer, so no caller can add, hide or alter an entry.
      INSERT INTO mod_billing.opening_check_queue (txid, tenant_id, kind, group_id)
        VALUES (pg_current_xact_id()::text::bigint, NEW.tenant_id, 'posting', group_id)
        ON CONFLICT DO NOTHING;
      RETURN NEW;
    END;
    $function$"""

_ADMIT_OPENING_LATE_ITEM = r"""CREATE OR REPLACE FUNCTION mod_billing.admit_opening_late_item()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        DECLARE
            ev_win jsonb;
            win record; doc record; grp record; orig record;
            capture jsonb; room numeric; base numeric; undischarged numeric;
            n bigint; open_n bigint; applied numeric; other_n bigint;
        BEGIN
            -- Database time, never the caller's.
            NEW.recorded_at := clock_timestamp();
            -- House lock order: the account first, then the document.
            PERFORM 1 FROM mod_billing.billing_accounts a
             WHERE a.id = NEW.billing_account_id AND a.tenant_id = NEW.tenant_id
             FOR UPDATE;
            SELECT * INTO win FROM mod_billing.opening_windows w
             WHERE w.id = NEW.window_id AND w.tenant_id = NEW.tenant_id;
            ev_win := win.evidence::jsonb;
            IF win.id IS NULL OR NOT EXISTS (
                SELECT 1 FROM mod_billing.opening_window_seals s
                 WHERE s.window_id = win.id AND s.tenant_id = NEW.tenant_id)
            THEN
                RAISE EXCEPTION 'an opening late item needs the sealed opening window'
                  USING ERRCODE = 'check_violation';
            END IF;
            IF coalesce(ev_win->'window'->>'dual_control', 'on') <> 'off' THEN
                RAISE EXCEPTION 'opening late items are unsupported while the window binds dual control on'
                  USING ERRCODE = 'check_violation';
            END IF;
            capture := ev_win->'window'->'manifest'->'capture';
            IF NEW.source_installation_id IS DISTINCT FROM capture->>'installation_id'
               OR NEW.source_system IS DISTINCT FROM capture->>'source_system' THEN
                RAISE EXCEPTION 'an opening late item must name the sealed capture namespace'
                  USING ERRCODE = 'check_violation';
            END IF;
            -- A held partition takes no item until its governed admission.
            IF coalesce((SELECT s.evidence::jsonb->'command'->'held_account_ids'
                           FROM mod_billing.opening_window_seals s
                          WHERE s.window_id = win.id AND s.tenant_id = NEW.tenant_id),
                        '[]'::jsonb) ? NEW.billing_account_id::text
               AND NOT EXISTS (
                    SELECT 1 FROM mod_billing.opening_hold_admissions h
                     WHERE h.billing_account_id = NEW.billing_account_id
                       AND h.tenant_id = NEW.tenant_id)
            THEN
                RAISE EXCEPTION 'a held opening partition takes no opening late item before its admission'
                  USING ERRCODE = 'check_violation';
            END IF;
            SELECT * INTO doc FROM mod_billing.documents x
             WHERE x.id = NEW.document_id AND x.tenant_id = NEW.tenant_id
             FOR UPDATE;
            SELECT * INTO grp FROM mod_billing.posting_groups g
             WHERE g.id = NEW.posting_group_id AND g.tenant_id = NEW.tenant_id;
            IF doc.id IS NULL OR grp.id IS NULL OR doc.document_kind <> 'invoice'
               OR doc.issued_at IS NULL
               OR doc.billing_account_id IS DISTINCT FROM NEW.billing_account_id
               OR grp.billing_account_id IS DISTINCT FROM NEW.billing_account_id
               OR doc.currency <> NEW.currency OR doc.minor_units <> NEW.minor_units
               OR grp.currency <> NEW.currency OR grp.minor_units <> NEW.minor_units
               OR NEW.receivable_delta <> round(NEW.receivable_delta, NEW.minor_units)
               OR grp.group_kind <> (CASE NEW.kind
                    WHEN 'debit' THEN 'opening_late_debit_recorded'
                    WHEN 'credit' THEN 'opening_late_credit_applied'
                    ELSE 'opening_late_item_reversed' END)
            THEN
                RAISE EXCEPTION 'an opening late item needs its issued invoice, group and exact money'
                  USING ERRCODE = 'check_violation';
            END IF;
            IF EXISTS (
                SELECT 1 FROM mod_billing.document_events e
                 WHERE e.document_id = NEW.document_id
                   AND e.tenant_id = NEW.tenant_id AND e.event_kind = 'voided'
            ) THEN
                RAISE EXCEPTION 'a voided invoice cannot take an opening late item'
                  USING ERRCODE = 'check_violation';
            END IF;

            IF NEW.kind = 'debit' THEN
                IF doc.authoring_mode <> 'opening_late_item' OR doc.obligation_id IS NOT NULL
                   OR doc.grand_total < NEW.receivable_delta THEN
                    RAISE EXCEPTION 'an opening late debit needs its opening late document'
                      USING ERRCODE = 'check_violation';
                END IF;
                IF EXISTS (
                    SELECT 1 FROM mod_billing.opening_receivable_bases b
                     WHERE b.tenant_id = NEW.tenant_id
                       AND b.installation_id = NEW.source_installation_id
                       AND b.source_system = NEW.source_system
                       AND b.source_invoice_key = NEW.source_key
                ) THEN
                    RAISE EXCEPTION 'the source invoice is carried by the opening'
                      USING ERRCODE = 'unique_violation';
                END IF;
                -- Also any key of the sealed manifest, held partitions included.
                IF EXISTS (
                    SELECT 1 FROM jsonb_array_elements(coalesce(
                        ev_win->'window'->'manifest'->'receivables',
                        '[]'::jsonb)) e
                     WHERE e->>'source_invoice_key' = NEW.source_key
                ) THEN
                    RAISE EXCEPTION 'the source invoice is in the sealed opening population'
                      USING ERRCODE = 'unique_violation';
                END IF;
                SELECT count(*) INTO n
                  FROM mod_billing.opening_late_items x
                 WHERE x.tenant_id = NEW.tenant_id AND x.kind = 'debit'
                   AND x.source_installation_id = NEW.source_installation_id
                   AND x.source_system = NEW.source_system
                   AND x.source_key = NEW.source_key;
                SELECT count(*) INTO open_n
                  FROM mod_billing.opening_late_items x
                 WHERE x.tenant_id = NEW.tenant_id AND x.kind = 'debit'
                   AND x.source_installation_id = NEW.source_installation_id
                   AND x.source_system = NEW.source_system
                   AND x.source_key = NEW.source_key
                   AND NOT EXISTS (
                       SELECT 1 FROM mod_billing.opening_late_items r
                        WHERE r.reverses_item_id = x.id AND r.tenant_id = x.tenant_id);
                IF open_n > 0 OR NEW.generation <> n + 1 THEN
                    RAISE EXCEPTION 'the source invoice already has an unreversed opening late debit'
                      USING ERRCODE = 'unique_violation';
                END IF;
                RETURN NEW;
            END IF;

            -- Credit or reversal: the room after the insert lies in [0, base].
            base := (CASE doc.authoring_mode
                WHEN 'opening_late_item' THEN (
                    SELECT d.receivable_delta FROM mod_billing.opening_late_items d
                     WHERE d.document_id = doc.id AND d.kind = 'debit'
                       AND d.tenant_id = NEW.tenant_id)
                WHEN 'imported_open_item' THEN (
                    SELECT b.initial_receivable FROM mod_billing.opening_receivable_bases b
                     WHERE b.document_id = doc.id AND b.tenant_id = NEW.tenant_id)
                ELSE doc.grand_total END);
            room := mod_billing.opening_invoice_room(NEW.document_id, NEW.tenant_id);
            IF base IS NULL OR room IS NULL
               OR room + NEW.receivable_delta < 0 OR room + NEW.receivable_delta > base THEN
                RAISE EXCEPTION 'an opening late item must keep the invoice room between zero and its base'
                  USING ERRCODE = 'check_violation';
            END IF;

            IF NEW.kind = 'credit' THEN
                IF NOT mod_billing.has_live_invoice_issuance(
                    NEW.document_id, NEW.billing_account_id, NEW.currency, NEW.minor_units, NEW.tenant_id)
                THEN
                    RAISE EXCEPTION 'an opening late credit needs a live invoice'
                      USING ERRCODE = 'check_violation';
                END IF;
                -- Frozen expected withholding not yet discharged or released
                -- is not room a credit may consume (components - discharges - releases).
                SELECT greatest(
                    coalesce((SELECT sum(c.tax_amount) FROM mod_billing.document_withholding_components c
                               WHERE c.document_id = NEW.document_id AND c.tenant_id = NEW.tenant_id), 0)
                    - coalesce((SELECT sum(w.amount_delta) FROM mod_billing.withholding_discharges w
                                 WHERE w.document_id = NEW.document_id AND w.tenant_id = NEW.tenant_id), 0)
                    - coalesce((SELECT sum(r.amount_delta) FROM mod_billing.withholding_releases r
                                 WHERE r.document_id = NEW.document_id AND r.tenant_id = NEW.tenant_id), 0),
                    0) INTO undischarged;
                IF -NEW.receivable_delta > room - undischarged THEN
                    RAISE EXCEPTION 'an opening late credit exceeds the non-withholding room'
                      USING ERRCODE = 'check_violation';
                END IF;
                -- One source credit note: one account, one total, never over it.
                PERFORM pg_advisory_xact_lock(hashtextextended(
                    NEW.tenant_id::text || '|' || NEW.source_installation_id || '|'
                    || NEW.source_system || '|credit|' || NEW.source_key, 0));
                SELECT count(*) FILTER (WHERE x.billing_account_id <> NEW.billing_account_id
                                           OR x.source_total IS DISTINCT FROM NEW.source_total
                                           OR x.source_number IS DISTINCT FROM NEW.source_number),
                       coalesce(sum(-x.receivable_delta), 0)
                  INTO other_n, applied
                  FROM mod_billing.opening_late_items x
                 WHERE x.tenant_id = NEW.tenant_id AND x.generation IS NULL
                   AND x.source_installation_id = NEW.source_installation_id
                   AND x.source_system = NEW.source_system
                   AND x.source_key = NEW.source_key;
                IF other_n > 0 OR applied - NEW.receivable_delta > NEW.source_total THEN
                    RAISE EXCEPTION 'an opening late credit stays on one account and within its credit note total'
                      USING ERRCODE = 'check_violation';
                END IF;
                RETURN NEW;
            END IF;

            -- Reversal: the exact negation of an unreversed debit or credit.
            SELECT * INTO orig FROM mod_billing.opening_late_items o
             WHERE o.id = NEW.reverses_item_id AND o.tenant_id = NEW.tenant_id;
            IF orig.id IS NULL OR orig.kind = 'reversal'
               OR NEW.receivable_delta <> -orig.receivable_delta
               OR NEW.billing_account_id <> orig.billing_account_id
               OR NEW.document_id <> orig.document_id OR NEW.window_id <> orig.window_id
               OR NEW.currency <> orig.currency OR NEW.minor_units <> orig.minor_units
               OR NEW.source_installation_id <> orig.source_installation_id
               OR NEW.source_system <> orig.source_system OR NEW.source_key <> orig.source_key
               OR NEW.source_number IS DISTINCT FROM orig.source_number
               OR NEW.generation IS DISTINCT FROM orig.generation
               OR NEW.source_total IS DISTINCT FROM orig.source_total
            THEN
                RAISE EXCEPTION 'an opening late reversal must be the exact negation of its item'
                  USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END;
        $function$"""

_ADMIT_PLATFORM_OPENING_RECEIPT = r"""CREATE OR REPLACE FUNCTION mod_billing.admit_platform_opening_receipt()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
    DECLARE account record; grp record; original record; ev_new jsonb; ev_original jsonb;
    BEGIN
      ev_new := NEW.evidence::jsonb;
      SELECT * INTO account FROM mod_billing.platform_billing_accounts x WHERE x.id = NEW.billing_account_id FOR UPDATE;
      SELECT * INTO grp FROM mod_billing.platform_posting_groups x WHERE x.id = NEW.posting_group_id;
      IF
        jsonb_typeof(ev_new) IS DISTINCT FROM 'object' OR ev_new->'scope' IS DISTINCT FROM '{}'::jsonb
        OR NEW.evidence_digest !~ '^[0-9a-f]{64}$'
        OR (ev_new->>'billing_account_id') IS DISTINCT FROM NEW.billing_account_id::text
        OR (ev_new->>'posting_group_id') IS DISTINCT FROM NEW.posting_group_id::text
        OR (ev_new->>'recorded_at')::timestamptz IS DISTINCT FROM NEW.recorded_at
        OR account.id IS NULL OR grp.id IS NULL OR grp.billing_account_id <> NEW.billing_account_id
        OR account.currency <> NEW.currency OR account.minor_units <> NEW.minor_units
        OR grp.currency <> NEW.currency OR grp.minor_units <> NEW.minor_units
        OR NEW.minor_units NOT BETWEEN 0 AND 6 OR grp.reverses_group_id IS NOT NULL

        OR NEW.total_residual::text IN ('NaN', 'Infinity', '-Infinity') OR (NEW.total_residual <= 0 AND NOT ((ev_new->'total_receivable'->>'amount')::numeric > 0))
        OR NEW.total_residual <> round(NEW.total_residual, NEW.minor_units)
        OR NEW.request_digest !~ '^[0-9a-f]{64}$' OR NEW.manifest_fingerprint !~ '^[0-9a-f]{64}$'
        OR trim(NEW.request_identity) = '' OR trim(NEW.migration_authority_ref) = ''
        OR grp.source_ref <> NEW.request_identity
        OR (ev_new->>'receipt_id') IS DISTINCT FROM NEW.id::text
        OR (ev_new->>'receipt_kind') IS DISTINCT FROM NEW.receipt_kind
        OR (ev_new->>'original_receipt_id') IS DISTINCT FROM NEW.original_receipt_id::text
        OR (ev_new->>'manifest_fingerprint') IS DISTINCT FROM NEW.manifest_fingerprint
        OR (ev_new->>'request_identity') IS DISTINCT FROM NEW.request_identity
        OR (ev_new->>'request_digest') IS DISTINCT FROM NEW.request_digest
        OR (ev_new->'total_residual'->>'amount')::numeric IS DISTINCT FROM NEW.total_residual
        OR (ev_new->'total_residual'->>'currency') IS DISTINCT FROM NEW.currency
        OR (ev_new->'total_residual'->>'minor_units')::integer IS DISTINCT FROM NEW.minor_units
        OR (ev_new->'partition'->>'account_id') IS DISTINCT FROM NEW.billing_account_id::text
        OR (ev_new->'partition'->>'currency') IS DISTINCT FROM NEW.currency
        OR (ev_new->'partition'->>'precision')::integer IS DISTINCT FROM NEW.minor_units
        OR (ev_new->'target'->>'expected_position_fingerprint') IS DISTINCT FROM NEW.expected_target_fingerprint
        OR (ev_new->'target'->>'posting_watermark') IS DISTINCT FROM NEW.expected_target_watermark
        OR (ev_new->'target'->>'account_id') IS DISTINCT FROM NEW.billing_account_id::text
        OR (ev_new->'target'->>'currency') IS DISTINCT FROM NEW.currency
        OR (ev_new->'target'->>'precision')::integer IS DISTINCT FROM NEW.minor_units
        OR (ev_new->'target'->'scope') IS DISTINCT FROM ev_new->'scope'
        OR (ev_new->'manifest'->'scope') IS DISTINCT FROM ev_new->'scope'
        OR (ev_new->'verification'->'scope') IS DISTINCT FROM ev_new->'scope'
        OR (ev_new->'verification'->>'command_digest') IS DISTINCT FROM NEW.request_digest
        OR (ev_new->'verification'->>'migration_authority_ref') IS DISTINCT FROM NEW.migration_authority_ref
        OR nullif(trim(ev_new->'verification'->>'migration_authority_proof_ref'), '') IS NULL
        OR (ev_new->>'occurred_at')::timestamptz IS DISTINCT FROM grp.occurred_at
        OR jsonb_typeof(ev_new->'lot_ids') IS DISTINCT FROM 'array'
      THEN RAISE EXCEPTION 'invalid immutable opening receipt envelope' USING ERRCODE = 'check_violation'; END IF;
      IF NEW.receipt_kind = 'import' THEN
        IF NEW.original_receipt_id IS NOT NULL OR grp.group_kind <> (CASE WHEN ev_new ? 'total_receivable' THEN 'opening_account_imported' ELSE 'opening_cash_imported' END)
          OR grp.source_version <> 1 OR NEW.expected_target_watermark <> 'none'
          OR EXISTS (SELECT 1 FROM mod_billing.platform_posting_groups x WHERE x.billing_account_id = NEW.billing_account_id AND x.id <> NEW.posting_group_id)
          OR EXISTS (SELECT 1 FROM mod_billing.platform_confirmed_settlements x WHERE x.billing_account_id = NEW.billing_account_id)
          OR EXISTS (SELECT 1 FROM mod_billing.platform_rated_obligations x WHERE x.billing_account_id = NEW.billing_account_id)
          OR EXISTS (SELECT 1 FROM mod_billing.platform_documents x WHERE x.billing_account_id = NEW.billing_account_id AND (NOT (ev_new ? 'total_receivable') OR x.authoring_mode <> 'imported_open_item'))
          OR EXISTS (SELECT 1 FROM mod_billing.platform_opening_import_receipts x WHERE x.billing_account_id = NEW.billing_account_id)
          OR (ev_new->'verification'->>'operation') IS DISTINCT FROM (CASE WHEN ev_new ? 'total_receivable' THEN 'billing.opening.import.v2' ELSE 'billing.opening.import.v1' END)
          OR (ev_new->'verification'->>'manifest_fingerprint') IS DISTINCT FROM NEW.manifest_fingerprint
          OR (ev_new->'verification'->'partition') IS DISTINCT FROM ev_new->'partition'
          OR (ev_new->'verification'->'target') IS DISTINCT FROM ev_new->'target'
          OR (ev_new->'verification'->>'installation_id') IS DISTINCT FROM (ev_new->'manifest'->'capture'->>'installation_id')
          OR (ev_new->'verification'->>'source_authority_ref') IS DISTINCT FROM (ev_new->'manifest'->'capture'->>'source_authority_ref')
          OR nullif(trim(ev_new->'verification'->>'source_binding_proof_ref'), '') IS NULL
          OR nullif(trim(ev_new->'verification'->>'cash_lifecycle_proof_ref'), '') IS NULL
        THEN RAISE EXCEPTION 'opening import requires pristine target and exact import-qualified proof' USING ERRCODE = 'check_violation'; END IF;
      ELSIF NEW.receipt_kind = 'unwind' THEN
        SELECT * INTO original FROM mod_billing.platform_opening_import_receipts x WHERE x.id = NEW.original_receipt_id;
        ev_original := original.evidence::jsonb;
        IF original.id IS NULL OR original.id = NEW.id OR original.receipt_kind <> 'import'
          OR original.billing_account_id <> NEW.billing_account_id OR original.currency <> NEW.currency OR original.minor_units <> NEW.minor_units
          OR original.total_residual <> NEW.total_residual OR original.manifest_fingerprint <> NEW.manifest_fingerprint
          OR grp.group_kind <> (CASE WHEN ev_new ? 'total_receivable' THEN 'opening_account_import_reversed' ELSE 'opening_cash_import_reversed' END)
          OR ev_new->'lot_ids' IS DISTINCT FROM ev_original->'lot_ids'
          OR ev_new->'manifest' IS DISTINCT FROM ev_original->'manifest'
          OR ev_new->'target' IS DISTINCT FROM ev_original->'target'
          OR (ev_new->'verification'->>'operation') IS DISTINCT FROM (CASE WHEN ev_new ? 'total_receivable' THEN 'billing.opening.import.reverse.v2' ELSE 'billing.opening.import.reverse.v1' END)
          OR (ev_new->'verification'->>'receipt_id') IS DISTINCT FROM original.id::text
          OR (ev_new->'verification'->>'receipt_evidence_digest') IS DISTINCT FROM original.evidence_digest
          OR (ev_new->'verification'->>'original_posting_group_id') IS DISTINCT FROM original.posting_group_id::text
          OR (ev_new->'verification'->>'billing_account_id') IS DISTINCT FROM NEW.billing_account_id::text
          OR (ev_new->'verification'->>'currency') IS DISTINCT FROM NEW.currency
          OR (ev_new->'verification'->>'precision')::integer IS DISTINCT FROM NEW.minor_units
          OR EXISTS (SELECT 1 FROM mod_billing.platform_opening_cash_lots x
              WHERE x.receipt_id = original.id AND x.residual_amount <>
                (SELECT coalesce(sum(e.amount_delta), 0) FROM mod_billing.platform_opening_cash_effects e WHERE e.lot_id = x.id ))
        THEN RAISE EXCEPTION 'opening unwind requires exact original and zero net dependent use' USING ERRCODE = 'check_violation'; END IF;
      ELSE RAISE EXCEPTION 'unsupported opening receipt kind' USING ERRCODE = 'check_violation'; END IF;
      RETURN NEW;
    END;
    $function$"""

_GUARD_PLATFORM_OPENING_WINDOW = r"""CREATE OR REPLACE FUNCTION mod_billing.guard_platform_opening_window()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog'
AS $function$
    DECLARE ev_new jsonb;
    BEGIN
      IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'opening custody is permanent' USING ERRCODE = '23514'; END IF;
      PERFORM mod_billing.check_platform_opening_principal(NEW.principal_oid, NEW.principal_name);
      IF TG_OP = 'UPDATE' THEN
        IF NEW.id IS DISTINCT FROM OLD.id
          OR NEW.created_at IS DISTINCT FROM OLD.created_at
          OR NEW.epoch IS DISTINCT FROM OLD.epoch
          OR NEW.manifest_version IS DISTINCT FROM OLD.manifest_version
          OR NEW.manifest_fingerprint IS DISTINCT FROM OLD.manifest_fingerprint
          OR NEW.principal_name IS DISTINCT FROM OLD.principal_name
          OR NEW.principal_oid IS DISTINCT FROM OLD.principal_oid
          OR NEW.provision_authority_ref IS DISTINCT FROM OLD.provision_authority_ref
          OR NEW.evidence_digest IS DISTINCT FROM OLD.evidence_digest
          OR NEW.evidence::text IS DISTINCT FROM OLD.evidence::text
          OR NEW.generation <> OLD.generation + 1 OR current_user <> NEW.principal_name
          OR (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = current_user) <> NEW.principal_oid
        THEN RAISE EXCEPTION 'opening window binding is immutable' USING ERRCODE = '42501'; END IF;
      ELSE
        ev_new := NEW.evidence::jsonb;
        IF current_user <> 'app_admin' OR NEW.generation <> 0
          OR EXISTS (SELECT 1 FROM mod_billing.platform_opening_import_receipts x WHERE x.receipt_kind = 'import')
          OR ev_new->'window'->'scope' IS DISTINCT FROM '{}'::jsonb
          OR ev_new->'window'->>'window_id' IS DISTINCT FROM NEW.id::text
          OR ev_new->'window'->>'epoch' IS DISTINCT FROM NEW.epoch::text
          OR (ev_new->'window'->>'manifest_version')::integer IS DISTINCT FROM NEW.manifest_version
          OR ev_new->'window'->>'manifest_fingerprint' IS DISTINCT FROM NEW.manifest_fingerprint
          OR ev_new->'window'->>'principal_name' IS DISTINCT FROM NEW.principal_name
          OR (ev_new->'window'->>'principal_oid')::bigint IS DISTINCT FROM NEW.principal_oid
          OR ev_new->'window'->>'provision_authority_ref' IS DISTINCT FROM NEW.provision_authority_ref
          OR nullif(trim(NEW.provision_authority_ref),'') IS NULL
          OR ev_new->'window'->>'dual_control' IS NULL
          OR ev_new->'window'->>'dual_control' NOT IN ('on','off')
          OR ev_new->'window'->'manifest'->'scope' IS DISTINCT FROM '{}'::jsonb
          OR jsonb_typeof(ev_new->'window'->'manifest'->'population') IS DISTINCT FROM 'array'
          OR jsonb_typeof(ev_new->'window'->'manifest'->'controls') IS DISTINCT FROM 'array'
          OR ev_new->'verification'->>'operation' IS DISTINCT FROM 'billing.opening.window.provision.v1'
          OR ev_new->'verification'->'scope' IS DISTINCT FROM '{}'::jsonb
          OR ev_new->'verification'->>'window_id' IS DISTINCT FROM NEW.id::text
          OR ev_new->'verification'->>'epoch' IS DISTINCT FROM NEW.epoch::text
          OR ev_new->'verification'->>'manifest_fingerprint' IS DISTINCT FROM NEW.manifest_fingerprint
          OR ev_new->'verification'->>'principal_name' IS DISTINCT FROM NEW.principal_name
          OR (ev_new->'verification'->>'principal_oid')::bigint IS DISTINCT FROM NEW.principal_oid
          OR ev_new->'verification'->>'authority_ref' IS DISTINCT FROM NEW.provision_authority_ref
          OR nullif(trim(ev_new->'verification'->>'complete_population_proof_ref'),'') IS NULL
          OR nullif(trim(ev_new->'verification'->>'authority_proof_ref'),'') IS NULL
        THEN RAISE EXCEPTION 'explicit migrator provision required; no historical bootstrap' USING ERRCODE = '42501'; END IF;
      END IF;
      RETURN NEW;
    END $function$"""

_CAPTURE_PLATFORM_OPENING_ADMISSION = r"""CREATE OR REPLACE FUNCTION mod_billing.capture_platform_opening_admission()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog'
AS $function$
    DECLARE bound record; ev_new jsonb;
    BEGIN
      IF NEW.receipt_kind <> 'import' THEN RETURN NEW; END IF;
      ev_new := NEW.evidence::jsonb;
      SELECT * INTO bound FROM mod_billing.platform_opening_windows x WHERE true;
      IF NEW.manifest_fingerprint <> bound.manifest_fingerprint
        OR bound.manifest_version <> (CASE WHEN ev_new ? 'total_receivable' THEN 2 ELSE 1 END)
        OR ev_new->'manifest' IS DISTINCT FROM bound.evidence::jsonb->'window'->'manifest'
      THEN RAISE EXCEPTION 'opening window binds one complete manifest' USING ERRCODE = '23514'; END IF;
      -- A sealed window's population is immutable: a held admission is audited in
      -- opening_hold_admissions, never added to the sealed population.
      IF EXISTS (SELECT 1 FROM mod_billing.platform_opening_window_seals s WHERE s.window_id = bound.id) THEN RETURN NEW; END IF;
      INSERT INTO mod_billing.platform_opening_window_admissions
        (id, window_id, receipt_id, billing_account_id, request_identity, request_digest, manifest_fingerprint)
        VALUES (NEW.id, bound.id, NEW.id, NEW.billing_account_id, NEW.request_identity, NEW.request_digest, NEW.manifest_fingerprint);
      RETURN NEW;
    END $function$"""

_ADMIT_PLATFORM_OPENING_LOT = r"""CREATE OR REPLACE FUNCTION mod_billing.admit_platform_opening_lot()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
    DECLARE account record; grp record; receipt record; source jsonb; source_sequence bigint; ev_receipt jsonb;
    BEGIN
      SELECT * INTO account FROM mod_billing.platform_billing_accounts x WHERE x.id = NEW.billing_account_id FOR UPDATE;
      SELECT * INTO grp FROM mod_billing.platform_posting_groups x WHERE x.id = NEW.posting_group_id;
      SELECT * INTO receipt FROM mod_billing.platform_opening_import_receipts x WHERE x.id = NEW.receipt_id;
      ev_receipt := receipt.evidence::jsonb;
      source := NEW.evidence::jsonb->'source';
      IF
        jsonb_typeof(NEW.evidence::jsonb) IS DISTINCT FROM 'object' OR NEW.evidence::jsonb->'scope' IS DISTINCT FROM '{}'::jsonb
        OR NEW.evidence_digest !~ '^[0-9a-f]{64}$'
        OR (NEW.evidence::jsonb->>'billing_account_id') IS DISTINCT FROM NEW.billing_account_id::text
        OR (NEW.evidence::jsonb->>'posting_group_id') IS DISTINCT FROM NEW.posting_group_id::text
        OR (NEW.evidence::jsonb->>'recorded_at')::timestamptz IS DISTINCT FROM NEW.recorded_at
        OR account.id IS NULL OR grp.id IS NULL OR grp.billing_account_id <> NEW.billing_account_id
        OR account.currency <> NEW.currency OR account.minor_units <> NEW.minor_units
        OR grp.currency <> NEW.currency OR grp.minor_units <> NEW.minor_units
        OR NEW.minor_units NOT BETWEEN 0 AND 6 OR grp.reverses_group_id IS NOT NULL
     OR receipt.id IS NULL OR receipt.receipt_kind <> 'import'
        OR receipt.billing_account_id <> NEW.billing_account_id OR receipt.posting_group_id <> NEW.posting_group_id
        OR receipt.currency <> NEW.currency OR receipt.minor_units <> NEW.minor_units
        OR grp.group_kind <> (CASE WHEN ev_receipt ? 'total_receivable' THEN 'opening_account_imported' ELSE 'opening_cash_imported' END) OR NEW.sequence < 1
        OR NEW.gross_amount::text IN ('NaN', 'Infinity', '-Infinity')
        OR NEW.historical_consumed::text IN ('NaN', 'Infinity', '-Infinity')
        OR NEW.residual_amount::text IN ('NaN', 'Infinity', '-Infinity')
        OR NEW.gross_amount < 0 OR NEW.historical_consumed < 0 OR NEW.residual_amount < 0
        OR NEW.gross_amount - NEW.historical_consumed <> NEW.residual_amount
        OR NEW.gross_amount <> round(NEW.gross_amount, NEW.minor_units)
        OR NEW.historical_consumed <> round(NEW.historical_consumed, NEW.minor_units)
        OR NEW.residual_amount <> round(NEW.residual_amount, NEW.minor_units)
        OR (NEW.evidence::jsonb->>'lot_id') IS DISTINCT FROM NEW.id::text
        OR (NEW.evidence::jsonb->>'receipt_id') IS DISTINCT FROM NEW.receipt_id::text
        OR (NEW.evidence::jsonb->>'sequence')::integer IS DISTINCT FROM NEW.sequence
        OR (source->>'source_system') IS DISTINCT FROM NEW.source_system
        OR (source->>'source_settlement_key') IS DISTINCT FROM NEW.source_settlement_key
        OR (source->'partition') IS DISTINCT FROM ev_receipt->'partition'
        OR (source->>'gross_minor')::numeric / power(10::numeric, NEW.minor_units) IS DISTINCT FROM NEW.gross_amount
        OR (source->>'residual_minor')::numeric / power(10::numeric, NEW.minor_units) IS DISTINCT FROM NEW.residual_amount
        OR (NEW.evidence::jsonb->'initial_amount'->>'amount')::numeric IS DISTINCT FROM NEW.residual_amount
        OR (NEW.evidence::jsonb->'initial_amount'->>'currency') IS DISTINCT FROM NEW.currency
        OR (NEW.evidence::jsonb->'initial_amount'->>'minor_units')::integer IS DISTINCT FROM NEW.minor_units
        OR nullif(trim(source->'confirmation'->>'owner'), '') IS NULL
        OR nullif(trim(source->'confirmation'->>'reference'), '') IS NULL
        OR nullif(trim(source->'confirmation'->>'version'), '') IS NULL
        OR nullif(trim(source->'confirmation'->>'evidence_digest'), '') IS NULL
        OR (source->'confirmation'->>'cash_amount_minor')::numeric / power(10::numeric, NEW.minor_units) IS DISTINCT FROM NEW.gross_amount
        OR (source->'confirmation'->>'currency') IS DISTINCT FROM NEW.currency
        OR (source->'confirmation'->>'precision')::integer IS DISTINCT FROM NEW.minor_units
        OR NOT EXISTS (SELECT 1 FROM jsonb_array_elements(ev_receipt->'manifest'->'cash_lots') e WHERE e = source)
        OR (SELECT coalesce(sum((e->>'amount_minor')::numeric), 0) / power(10::numeric, NEW.minor_units)
            FROM jsonb_array_elements(source->'consumptions') e) IS DISTINCT FROM NEW.historical_consumed
        OR EXISTS (SELECT 1 FROM jsonb_array_elements(source->'consumptions') e
            WHERE e->>'kind' NOT IN ('allocation', 'refund', 'reservation')
              OR nullif(trim(e->>'ledger_ref'), '') IS NULL OR nullif(trim(e->>'target_ref'), '') IS NULL
              OR e->>'reverses_ref' IS NOT NULL OR (e->>'amount_minor')::numeric < 0)
      THEN RAISE EXCEPTION 'invalid exact opening lot evidence' USING ERRCODE = 'check_violation'; END IF;
      SELECT position INTO source_sequence FROM (
          SELECT e.value, row_number() OVER (ORDER BY e.ordinality) AS position
          FROM jsonb_array_elements(ev_receipt->'manifest'->'cash_lots') WITH ORDINALITY e(value, ordinality)
          WHERE e.value->'partition' = ev_receipt->'partition'
      ) ordered WHERE value = source;
      IF source_sequence IS DISTINCT FROM NEW.sequence THEN
        RAISE EXCEPTION 'opening lot must preserve selected source order' USING ERRCODE = 'check_violation';
      END IF;
      RETURN NEW;
    END;
    $function$"""

_ADMIT_PLATFORM_RECEIVABLE_BASIS = r"""CREATE OR REPLACE FUNCTION mod_billing.admit_platform_receivable_basis()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
    DECLARE basis record; doc record; receipt record; grp record; original jsonb; source jsonb; discharged numeric; scale numeric; ev_receipt jsonb;
    BEGIN
      PERFORM 1 FROM mod_billing.platform_billing_accounts x WHERE x.id = NEW.billing_account_id FOR UPDATE;
      SELECT * INTO doc FROM mod_billing.platform_documents x WHERE x.id = NEW.document_id;
      SELECT * INTO receipt FROM mod_billing.platform_opening_import_receipts x WHERE x.id = NEW.receipt_id;
      ev_receipt := receipt.evidence::jsonb;
      SELECT * INTO grp FROM mod_billing.platform_posting_groups x WHERE x.id = NEW.posting_group_id;
      source := NEW.evidence::jsonb->'source'; original := source->'original'; scale := power(10::numeric, NEW.minor_units);
      SELECT coalesce(sum((e->>'amount_minor')::numeric),0) / scale INTO discharged FROM jsonb_array_elements(source->'historical_discharges') e;
      IF doc.id IS NULL OR receipt.id IS NULL OR grp.id IS NULL OR receipt.receipt_kind <> 'import'
        OR grp.group_kind <> 'opening_account_imported' OR grp.source_version <> NEW.source_version
        OR receipt.posting_group_id <> grp.id OR receipt.billing_account_id <> NEW.billing_account_id
        OR NEW.source_version <> 1 OR NEW.sequence < 1 OR NEW.minor_units NOT BETWEEN 0 AND 6
        OR NEW.initial_receivable::text IN ('NaN','Infinity','-Infinity') OR NEW.initial_receivable <= 0
        OR NEW.initial_receivable <> round(NEW.initial_receivable, NEW.minor_units)
        OR NEW.evidence_digest !~ '^[0-9a-f]{64}$'
        OR NEW.evidence::jsonb->'scope' IS DISTINCT FROM '{}'::jsonb
        OR NEW.evidence::jsonb->>'basis_id' IS DISTINCT FROM NEW.id::text
        OR NEW.evidence::jsonb->>'receipt_id' IS DISTINCT FROM NEW.receipt_id::text
        OR NEW.evidence::jsonb->>'document_id' IS DISTINCT FROM NEW.document_id::text
        OR NEW.evidence::jsonb->>'billing_account_id' IS DISTINCT FROM NEW.billing_account_id::text
        OR NEW.evidence::jsonb->>'posting_group_id' IS DISTINCT FROM NEW.posting_group_id::text
        OR (NEW.evidence::jsonb->>'source_version')::bigint IS DISTINCT FROM NEW.source_version
        OR (NEW.evidence::jsonb->>'sequence')::integer IS DISTINCT FROM NEW.sequence
        OR NEW.evidence::jsonb->>'installation_id' IS DISTINCT FROM NEW.installation_id
        OR NEW.evidence::jsonb->>'source_system' IS DISTINCT FROM NEW.source_system
        OR NEW.evidence::jsonb->>'source_invoice_key' IS DISTINCT FROM NEW.source_invoice_key
        OR (NEW.evidence::jsonb->>'recorded_at')::timestamptz IS DISTINCT FROM NEW.recorded_at
        OR NEW.evidence::jsonb->>'manifest_fingerprint' IS DISTINCT FROM receipt.manifest_fingerprint
        OR (NEW.evidence::jsonb->'initial_receivable'->>'amount')::numeric IS DISTINCT FROM NEW.initial_receivable
        OR NEW.evidence::jsonb->'initial_receivable'->>'currency' IS DISTINCT FROM NEW.currency
        OR (NEW.evidence::jsonb->'initial_receivable'->>'minor_units')::integer IS DISTINCT FROM NEW.minor_units
        OR NEW.installation_id IS DISTINCT FROM ev_receipt->'manifest'->'capture'->>'installation_id'
        OR NEW.source_system IS DISTINCT FROM ev_receipt->'manifest'->'capture'->>'source_system'
        OR source->>'source_invoice_key' IS DISTINCT FROM NEW.source_invoice_key
        OR source->'partition' IS DISTINCT FROM ev_receipt->'partition'
        OR (source->>'residual_minor')::numeric / scale IS DISTINCT FROM NEW.initial_receivable
        OR original IS NULL OR jsonb_typeof(original) <> 'object'
        OR original->>'document_number' IS DISTINCT FROM doc.document_number
        OR (original->>'issued_at')::timestamptz IS DISTINCT FROM doc.issued_at
        OR (original->'grand_total'->>'amount')::numeric IS DISTINCT FROM doc.grand_total
        OR (original->'subtotal'->>'amount')::numeric IS DISTINCT FROM doc.subtotal
        OR (original->'tax_total'->>'amount')::numeric IS DISTINCT FROM doc.tax_total
        OR doc.subtotal + doc.tax_total <> doc.grand_total OR discharged < 0
        OR doc.grand_total - discharged <> NEW.initial_receivable
        OR doc.authoring_mode <> 'imported_open_item' OR doc.obligation_id IS NOT NULL
        OR doc.document_kind <> 'invoice' OR doc.issued_at IS NULL OR doc.credits_document_id IS NOT NULL
        OR doc.billing_account_id <> NEW.billing_account_id OR doc.currency <> NEW.currency OR doc.minor_units <> NEW.minor_units
        OR (ev_receipt->'basis_ids'->>(NEW.sequence-1)) IS DISTINCT FROM NEW.id::text
        OR NOT EXISTS (SELECT 1 FROM jsonb_array_elements(ev_receipt->'manifest'->'receivables') e WHERE e = source)
      THEN RAISE EXCEPTION 'opening receivable requires complete immutable original and exact residual basis' USING ERRCODE = 'check_violation'; END IF;
      RETURN NEW;
    END;
    $function$"""

_CHECK_PLATFORM_OPENING_ACCOUNT = r"""CREATE OR REPLACE FUNCTION mod_billing.check_platform_opening_account()
 RETURNS trigger
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO pg_catalog, pg_temp
AS $function$
    DECLARE v_group_id uuid;
    BEGIN
      IF TG_TABLE_NAME = 'platform_posting_groups' THEN v_group_id := NEW.id;
      ELSIF TG_TABLE_NAME = 'platform_opening_historical_discharge_claims' THEN
        SELECT x.posting_group_id INTO v_group_id FROM mod_billing.platform_opening_receivable_bases x WHERE x.id = NEW.basis_id;
      ELSIF TG_TABLE_NAME = 'platform_documents' THEN
        IF NEW.authoring_mode = 'imported_open_item' THEN
          SELECT x.posting_group_id INTO v_group_id FROM mod_billing.platform_opening_receivable_bases x WHERE x.document_id = NEW.id;
          IF v_group_id IS NULL THEN RAISE EXCEPTION 'imported document has no immutable opening basis' USING ERRCODE = 'check_violation'; END IF;
        ELSIF NEW.document_kind = 'credit_note' THEN
          SELECT x.id INTO v_group_id FROM mod_billing.platform_posting_groups x WHERE x.source_ref = 'credit_note:' || NEW.id::text;
        ELSE RETURN NEW; END IF;
      ELSIF TG_TABLE_NAME = 'platform_invoice_document_facts' THEN
        RETURN NEW;
      ELSE v_group_id := NEW.posting_group_id; END IF;
      IF v_group_id IS NULL THEN RETURN NEW; END IF;
      -- Queue one commit-time check per (transaction, group); the queue is private
      -- to this definer, so no caller can add, hide or alter an entry.
      INSERT INTO mod_billing.platform_opening_check_queue (txid, kind, group_id)
        VALUES (pg_current_xact_id()::text::bigint, 'account', v_group_id)
        ON CONFLICT DO NOTHING;
      RETURN NEW;
    END;
    $function$"""

_CHECK_PLATFORM_OPENING_POSTING = r"""CREATE OR REPLACE FUNCTION mod_billing.check_platform_opening_posting()
 RETURNS trigger
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO pg_catalog, pg_temp
AS $function$
    DECLARE group_id uuid;
    BEGIN
      IF TG_TABLE_NAME = 'platform_posting_groups' THEN group_id := NEW.id;
      ELSE group_id := NEW.posting_group_id; END IF;
      -- Queue one commit-time check per (transaction, group); the queue is private
      -- to this definer, so no caller can add, hide or alter an entry.
      INSERT INTO mod_billing.platform_opening_check_queue (txid, kind, group_id)
        VALUES (pg_current_xact_id()::text::bigint, 'posting', group_id)
        ON CONFLICT DO NOTHING;
      RETURN NEW;
    END;
    $function$"""

_GUARD_OPENING_HOLD_ADMISSION = r"""CREATE OR REPLACE FUNCTION mod_billing.guard_opening_hold_admission()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog'
AS $function$
    DECLARE bound uuid; receipt record; refs jsonb; ev jsonb; manifest jsonb; dual text;
    BEGIN
      bound := mod_billing.touch_opening_window_held(NEW.tenant_id, NEW.billing_account_id);
      SELECT * INTO receipt FROM mod_billing.opening_import_receipts x WHERE x.id = NEW.receipt_id AND x.tenant_id = NEW.tenant_id;
      refs := NEW.approver_refs::jsonb; ev := NEW.evidence::jsonb;
      WITH s AS MATERIALIZED (SELECT w.evidence::jsonb AS wev FROM mod_billing.opening_windows w WHERE w.id = bound AND w.tenant_id = NEW.tenant_id)
      SELECT s.wev->'window'->'manifest', coalesce(s.wev->'window'->>'dual_control', 'on')
        INTO manifest, dual FROM s;
      -- Everything that is not an approval stays mandatory under both policies.
      IF bound <> NEW.window_id OR receipt.id IS NULL OR receipt.receipt_kind <> 'import'
        OR receipt.billing_account_id <> NEW.billing_account_id
        OR NEW.disposition_digest !~ '^sha256:[0-9a-f]{64}$'
        OR nullif(trim(NEW.maker_ref),'') IS NULL
        OR ev->>'maker_ref' IS DISTINCT FROM NEW.maker_ref
        OR ev->>'receipt_id' IS DISTINCT FROM NEW.receipt_id::text
        OR ev->>'billing_account_id' IS DISTINCT FROM NEW.billing_account_id::text
        OR ev->>'window_id' IS DISTINCT FROM NEW.window_id::text
        OR ev->'disposition'->>'disposition_digest' IS DISTINCT FROM NEW.disposition_digest
        OR dual IS NULL OR dual NOT IN ('on','off')
      THEN RAISE EXCEPTION 'hold admission requires exact receipt, disposition and maker-checker evidence' USING ERRCODE = '23514'; END IF;
      IF dual = 'on' THEN
        IF NEW.approval_request_id IS NULL
          OR jsonb_typeof(refs) IS DISTINCT FROM 'array' OR jsonb_array_length(refs) = 0
          OR refs ? NEW.maker_ref
          OR ev->'approval'->>'requester_ref' IS DISTINCT FROM NEW.maker_ref
          OR ev->'approval'->'approver_refs' IS DISTINCT FROM refs
          OR ev->'approval'->>'request_id' IS DISTINCT FROM NEW.approval_request_id::text
          OR (ev ? 'dual_control' AND ev->>'dual_control' IS DISTINCT FROM 'on')
        THEN RAISE EXCEPTION 'hold admission requires exact receipt, disposition and maker-checker evidence' USING ERRCODE = '23514'; END IF;
      ELSE
        IF NEW.approval_request_id IS NOT NULL
          OR jsonb_typeof(refs) IS DISTINCT FROM 'array' OR jsonb_array_length(refs) <> 0
          OR ev->'approval' IS DISTINCT FROM 'null'::jsonb
          OR ev->>'dual_control' IS DISTINCT FROM 'off'
        THEN RAISE EXCEPTION 'hold admission under dual_control off carries no approval and records it' USING ERRCODE = '23514'; END IF;
      END IF;
      -- ST-4c: the admitted partition closes exactly like a pre-seal one.
      IF NOT mod_billing.opening_variance_set_matches(NEW.tenant_id, bound, manifest, ARRAY[NEW.billing_account_id::text], false)
        OR mod_billing.opening_closure_defects(NEW.tenant_id, bound, manifest, ARRAY[NEW.billing_account_id::text], false) <> 0
      THEN RAISE EXCEPTION 'held partition does not close: recorded variances differ from the manifest or a control row is not zero' USING ERRCODE = '23514'; END IF;
      RETURN NEW;
    END $function$"""

_GUARD_PLATFORM_OPENING_HOLD_ADMISSION = r"""CREATE OR REPLACE FUNCTION mod_billing.guard_platform_opening_hold_admission()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog'
AS $function$
    DECLARE bound uuid; receipt record; refs jsonb; ev jsonb; manifest jsonb; dual text;
    BEGIN
      bound := mod_billing.touch_platform_opening_window_held(NEW.billing_account_id);
      SELECT * INTO receipt FROM mod_billing.platform_opening_import_receipts x WHERE x.id = NEW.receipt_id;
      refs := NEW.approver_refs::jsonb; ev := NEW.evidence::jsonb;
      WITH s AS MATERIALIZED (SELECT w.evidence::jsonb AS wev FROM mod_billing.platform_opening_windows w WHERE w.id = bound)
      SELECT s.wev->'window'->'manifest', coalesce(s.wev->'window'->>'dual_control', 'on')
        INTO manifest, dual FROM s;
      -- Everything that is not an approval stays mandatory under both policies.
      IF bound <> NEW.window_id OR receipt.id IS NULL OR receipt.receipt_kind <> 'import'
        OR receipt.billing_account_id <> NEW.billing_account_id
        OR NEW.disposition_digest !~ '^sha256:[0-9a-f]{64}$'
        OR nullif(trim(NEW.maker_ref),'') IS NULL
        OR ev->>'maker_ref' IS DISTINCT FROM NEW.maker_ref
        OR ev->>'receipt_id' IS DISTINCT FROM NEW.receipt_id::text
        OR ev->>'billing_account_id' IS DISTINCT FROM NEW.billing_account_id::text
        OR ev->>'window_id' IS DISTINCT FROM NEW.window_id::text
        OR ev->'disposition'->>'disposition_digest' IS DISTINCT FROM NEW.disposition_digest
        OR dual IS NULL OR dual NOT IN ('on','off')
      THEN RAISE EXCEPTION 'hold admission requires exact receipt, disposition and maker-checker evidence' USING ERRCODE = '23514'; END IF;
      IF dual = 'on' THEN
        IF NEW.approval_request_id IS NULL
          OR jsonb_typeof(refs) IS DISTINCT FROM 'array' OR jsonb_array_length(refs) = 0
          OR refs ? NEW.maker_ref
          OR ev->'approval'->>'requester_ref' IS DISTINCT FROM NEW.maker_ref
          OR ev->'approval'->'approver_refs' IS DISTINCT FROM refs
          OR ev->'approval'->>'request_id' IS DISTINCT FROM NEW.approval_request_id::text
          OR (ev ? 'dual_control' AND ev->>'dual_control' IS DISTINCT FROM 'on')
        THEN RAISE EXCEPTION 'hold admission requires exact receipt, disposition and maker-checker evidence' USING ERRCODE = '23514'; END IF;
      ELSE
        IF NEW.approval_request_id IS NOT NULL
          OR jsonb_typeof(refs) IS DISTINCT FROM 'array' OR jsonb_array_length(refs) <> 0
          OR ev->'approval' IS DISTINCT FROM 'null'::jsonb
          OR ev->>'dual_control' IS DISTINCT FROM 'off'
        THEN RAISE EXCEPTION 'hold admission under dual_control off carries no approval and records it' USING ERRCODE = '23514'; END IF;
      END IF;
      -- ST-4c: the admitted partition closes exactly like a pre-seal one.
      IF NOT mod_billing.opening_variance_set_matches(bound, manifest, ARRAY[NEW.billing_account_id::text], false)
        OR mod_billing.opening_closure_defects(bound, manifest, ARRAY[NEW.billing_account_id::text], false) <> 0
      THEN RAISE EXCEPTION 'held partition does not close: recorded variances differ from the manifest or a control row is not zero' USING ERRCODE = '23514'; END IF;
      RETURN NEW;
    END $function$"""

_OPENING_CLOSURE_DEFECTS_TENANT = r"""CREATE OR REPLACE FUNCTION mod_billing.opening_closure_defects(tenant uuid, identity uuid, manifest jsonb, accounts text[], include_batch boolean)
 RETURNS bigint
 LANGUAGE plpgsql
 STABLE
 SET search_path TO 'pg_catalog'
AS $function$
    DECLARE bad bigint; batch_bad bigint;
    BEGIN
      WITH ctl AS (
        SELECT (c->'partition'->>'account_id')::uuid AS acct,
          (c->>'collectible_receivable_minor')::numeric AS rec,
          (c->>'unapplied_customer_credit_minor')::numeric AS cred,
          (c->>'prepaid_funding_reserved_minor')::numeric AS fund
        FROM jsonb_array_elements(manifest->'controls') c
        WHERE (c->'partition'->>'account_id') = ANY(accounts)),
      mea AS (
        SELECT (m->'partition'->>'account_id')::uuid AS acct, (m->>'document_residual_minor')::numeric AS doc,
          (m->>'stored_balance_minor')::numeric AS sto, (m->>'rebuild_minor')::numeric AS reb
        FROM jsonb_array_elements(coalesce(manifest->'measures','[]'::jsonb)) m),
      tr AS (
        SELECT r.billing_account_id AS acct,
          sum((e.ev->'total_receivable'->>'amount')::numeric
              * power(10::numeric, (e.ev->'total_receivable'->>'minor_units')::int)) AS t,
          sum((e.ev->'total_residual'->>'amount')::numeric
              * power(10::numeric, (e.ev->'total_residual'->>'minor_units')::int)) AS lot
        FROM mod_billing.opening_import_receipts r
          CROSS JOIN LATERAL (SELECT r.evidence::jsonb AS ev OFFSET 0) e
        WHERE r.receipt_kind = 'import' AND r.tenant_id = tenant AND r.billing_account_id::text = ANY(accounts)
          AND NOT EXISTS (SELECT 1 FROM mod_billing.opening_import_receipts u
                WHERE u.original_receipt_id = r.id AND u.receipt_kind = 'unwind' AND u.tenant_id = tenant)
        GROUP BY 1),
      lots AS (
        SELECT DISTINCT c->'partition'->>'account_id' AS acct
        FROM jsonb_array_elements(coalesce(manifest->'cash_lots','[]'::jsonb)) c),
      va AS (
        SELECT x.billing_account_id AS acct, x.lane, x.basis, sum(x.amount_minor)::numeric AS v
        FROM mod_billing.opening_variances x
        WHERE x.window_id = identity AND x.tenant_id = tenant AND x.billing_account_id IS NOT NULL
          AND coalesce((SELECT e.kind FROM mod_billing.opening_variance_events e
                WHERE e.variance_id = x.id AND e.tenant_id = tenant ORDER BY e.seq DESC LIMIT 1), '') = 'recorded'
        GROUP BY 1, 2, 3)
      SELECT count(*) INTO bad FROM ctl
        LEFT JOIN mea ON mea.acct = ctl.acct LEFT JOIN tr ON tr.acct = ctl.acct
      WHERE mea.acct IS NULL
        OR ctl.rec <> coalesce(tr.t, 0) + coalesce((SELECT v FROM va WHERE va.acct = ctl.acct AND lane = 'receivable' AND basis = 'ledger_lane'), 0)
        OR ctl.cred <> coalesce((SELECT v FROM va WHERE va.acct = ctl.acct AND lane = 'customer_credit' AND basis = 'ledger_lane'), 0)
        OR ctl.fund <> coalesce((SELECT v FROM va WHERE va.acct = ctl.acct AND lane = 'prepaid_funding' AND basis = 'ledger_lane'), 0)
        OR mea.doc <> coalesce(tr.t, 0) + coalesce((SELECT sum(v) FROM va WHERE va.acct = ctl.acct AND basis = 'document_residual'), 0)
        OR mea.sto <> coalesce(tr.t, 0) + coalesce((SELECT sum(v) FROM va WHERE va.acct = ctl.acct AND basis = 'stored_balance'), 0)
        OR (mea.reb IS NOT NULL AND mea.reb <> coalesce(tr.t, 0) - coalesce(tr.lot, 0) + coalesce((SELECT sum(v) FROM va WHERE va.acct = ctl.acct AND basis = 'rebuild'), 0))
        OR (ctl.acct::text IN (SELECT acct FROM lots) AND (ctl.cred <> 0 OR ctl.fund <> 0
            OR EXISTS (SELECT 1 FROM va WHERE va.acct = ctl.acct AND lane IN ('customer_credit','prepaid_funding'))))
        OR (mea.reb IS NULL AND EXISTS (SELECT 1 FROM va WHERE va.acct = ctl.acct AND basis = 'rebuild'));
      batch_bad := 0;
      IF include_batch THEN
        WITH stated AS (
          SELECT b->>'currency' AS currency, b->>'lane' AS lane, b->>'basis' AS basis,
            (b->>'source_minor')::numeric AS source
          FROM jsonb_array_elements(coalesce(manifest->'batch_controls','[]'::jsonb)) b),
        got AS (
          SELECT x.currency, x.lane, x.basis, sum(x.amount_minor)::numeric AS v
          FROM mod_billing.opening_variances x
          WHERE x.window_id = identity AND x.tenant_id = tenant AND x.billing_account_id IS NULL
            AND coalesce((SELECT e.kind FROM mod_billing.opening_variance_events e
                  WHERE e.variance_id = x.id AND e.tenant_id = tenant ORDER BY e.seq DESC LIMIT 1), '') = 'recorded'
          GROUP BY 1, 2, 3)
        SELECT count(*) INTO batch_bad FROM stated FULL JOIN got USING (currency, lane, basis)
          WHERE coalesce(stated.source, 0) <> coalesce(got.v, 0);
      END IF;
      RETURN bad + batch_bad;
    END $function$"""

_OPENING_CLOSURE_DEFECTS_PLATFORM = r"""CREATE OR REPLACE FUNCTION mod_billing.opening_closure_defects(identity uuid, manifest jsonb, accounts text[], include_batch boolean)
 RETURNS bigint
 LANGUAGE plpgsql
 STABLE
 SET search_path TO 'pg_catalog'
AS $function$
    DECLARE bad bigint; batch_bad bigint;
    BEGIN
      WITH ctl AS (
        SELECT (c->'partition'->>'account_id')::uuid AS acct,
          (c->>'collectible_receivable_minor')::numeric AS rec,
          (c->>'unapplied_customer_credit_minor')::numeric AS cred,
          (c->>'prepaid_funding_reserved_minor')::numeric AS fund
        FROM jsonb_array_elements(manifest->'controls') c
        WHERE (c->'partition'->>'account_id') = ANY(accounts)),
      mea AS (
        SELECT (m->'partition'->>'account_id')::uuid AS acct, (m->>'document_residual_minor')::numeric AS doc,
          (m->>'stored_balance_minor')::numeric AS sto, (m->>'rebuild_minor')::numeric AS reb
        FROM jsonb_array_elements(coalesce(manifest->'measures','[]'::jsonb)) m),
      tr AS (
        SELECT r.billing_account_id AS acct,
          sum((e.ev->'total_receivable'->>'amount')::numeric
              * power(10::numeric, (e.ev->'total_receivable'->>'minor_units')::int)) AS t,
          sum((e.ev->'total_residual'->>'amount')::numeric
              * power(10::numeric, (e.ev->'total_residual'->>'minor_units')::int)) AS lot
        FROM mod_billing.platform_opening_import_receipts r
          CROSS JOIN LATERAL (SELECT r.evidence::jsonb AS ev OFFSET 0) e
        WHERE r.receipt_kind = 'import' AND r.billing_account_id::text = ANY(accounts)
          AND NOT EXISTS (SELECT 1 FROM mod_billing.platform_opening_import_receipts u
                WHERE u.original_receipt_id = r.id AND u.receipt_kind = 'unwind')
        GROUP BY 1),
      lots AS (
        SELECT DISTINCT c->'partition'->>'account_id' AS acct
        FROM jsonb_array_elements(coalesce(manifest->'cash_lots','[]'::jsonb)) c),
      va AS (
        SELECT x.billing_account_id AS acct, x.lane, x.basis, sum(x.amount_minor)::numeric AS v
        FROM mod_billing.platform_opening_variances x
        WHERE x.window_id = identity AND x.billing_account_id IS NOT NULL
          AND coalesce((SELECT e.kind FROM mod_billing.platform_opening_variance_events e
                WHERE e.variance_id = x.id ORDER BY e.seq DESC LIMIT 1), '') = 'recorded'
        GROUP BY 1, 2, 3)
      SELECT count(*) INTO bad FROM ctl
        LEFT JOIN mea ON mea.acct = ctl.acct LEFT JOIN tr ON tr.acct = ctl.acct
      WHERE mea.acct IS NULL
        OR ctl.rec <> coalesce(tr.t, 0) + coalesce((SELECT v FROM va WHERE va.acct = ctl.acct AND lane = 'receivable' AND basis = 'ledger_lane'), 0)
        OR ctl.cred <> coalesce((SELECT v FROM va WHERE va.acct = ctl.acct AND lane = 'customer_credit' AND basis = 'ledger_lane'), 0)
        OR ctl.fund <> coalesce((SELECT v FROM va WHERE va.acct = ctl.acct AND lane = 'prepaid_funding' AND basis = 'ledger_lane'), 0)
        OR mea.doc <> coalesce(tr.t, 0) + coalesce((SELECT sum(v) FROM va WHERE va.acct = ctl.acct AND basis = 'document_residual'), 0)
        OR mea.sto <> coalesce(tr.t, 0) + coalesce((SELECT sum(v) FROM va WHERE va.acct = ctl.acct AND basis = 'stored_balance'), 0)
        OR (mea.reb IS NOT NULL AND mea.reb <> coalesce(tr.t, 0) - coalesce(tr.lot, 0) + coalesce((SELECT sum(v) FROM va WHERE va.acct = ctl.acct AND basis = 'rebuild'), 0))
        OR (ctl.acct::text IN (SELECT acct FROM lots) AND (ctl.cred <> 0 OR ctl.fund <> 0
            OR EXISTS (SELECT 1 FROM va WHERE va.acct = ctl.acct AND lane IN ('customer_credit','prepaid_funding'))))
        OR (mea.reb IS NULL AND EXISTS (SELECT 1 FROM va WHERE va.acct = ctl.acct AND basis = 'rebuild'));
      batch_bad := 0;
      IF include_batch THEN
        WITH stated AS (
          SELECT b->>'currency' AS currency, b->>'lane' AS lane, b->>'basis' AS basis,
            (b->>'source_minor')::numeric AS source
          FROM jsonb_array_elements(coalesce(manifest->'batch_controls','[]'::jsonb)) b),
        got AS (
          SELECT x.currency, x.lane, x.basis, sum(x.amount_minor)::numeric AS v
          FROM mod_billing.platform_opening_variances x
          WHERE x.window_id = identity AND x.billing_account_id IS NULL
            AND coalesce((SELECT e.kind FROM mod_billing.platform_opening_variance_events e
                  WHERE e.variance_id = x.id ORDER BY e.seq DESC LIMIT 1), '') = 'recorded'
          GROUP BY 1, 2, 3)
        SELECT count(*) INTO batch_bad FROM stated FULL JOIN got USING (currency, lane, basis)
          WHERE coalesce(stated.source, 0) <> coalesce(got.v, 0);
      END IF;
      RETURN bad + batch_bad;
    END $function$"""


_RUN_OPENING_ACCOUNT = r"""CREATE OR REPLACE FUNCTION mod_billing.run_opening_account_check()
 RETURNS trigger
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO pg_catalog, pg_temp
AS $function$
    DECLARE v_group_id uuid; grp record; fact record; receipt record; original record; basis record; exposure record; ev_receipt jsonb; ev_original jsonb;
            v_payload jsonb; v_ar numeric; v_cash numeric; v_expected numeric; v_invoice_id uuid; v_n bigint;
            v_principal_id uuid; v_owner text; v_correlation text;
    BEGIN
      DELETE FROM mod_billing.opening_check_queue q WHERE q.txid = NEW.txid AND q.kind = NEW.kind AND q.group_id = NEW.group_id AND q.tenant_id = NEW.tenant_id;
      v_group_id := NEW.group_id;
      SELECT * INTO grp FROM mod_billing.posting_groups x WHERE x.id = v_group_id AND x.tenant_id = NEW.tenant_id;
      PERFORM 1 FROM mod_billing.billing_accounts x WHERE x.id = grp.billing_account_id AND x.tenant_id = NEW.tenant_id FOR UPDATE;
      IF grp.group_kind IN ('opening_account_imported','opening_account_import_reversed') THEN
        SELECT count(*) INTO v_n FROM mod_billing.accounting_facts x WHERE x.posting_group_id = v_group_id AND x.tenant_id = NEW.tenant_id;
        SELECT * INTO fact FROM mod_billing.accounting_facts x WHERE x.posting_group_id = v_group_id AND x.fact_version = 5 AND x.tenant_id = NEW.tenant_id;
        SELECT * INTO receipt FROM mod_billing.opening_import_receipts x WHERE x.posting_group_id = v_group_id AND x.tenant_id = NEW.tenant_id;
        ev_receipt := receipt.evidence::jsonb;
        v_payload := fact.fact_payload::jsonb;
        IF v_n <> 1 OR fact.id IS NULL OR receipt.id IS NULL OR grp.reverses_group_id IS NOT NULL
          OR fact.effect_kind <> grp.group_kind OR fact.source_system <> 'dotmac-billing' OR fact.source_authority <> 'internal'
          OR fact.fact_digest !~ '^[0-9a-f]{64}$' OR fact.occurred_at <> grp.occurred_at
          OR v_payload->'scope' IS DISTINCT FROM jsonb_build_object('tenant_id', NEW.tenant_id::text)
          OR v_payload->>'fact_id' IS DISTINCT FROM fact.id::text OR (v_payload->>'fact_version')::integer IS DISTINCT FROM 5
          OR v_payload->>'billing_account_id' IS DISTINCT FROM grp.billing_account_id::text
          OR v_payload->>'posting_group_id' IS DISTINCT FROM grp.id::text
          OR v_payload->>'effect_kind' IS DISTINCT FROM grp.group_kind
          OR v_payload->>'source_ref' IS DISTINCT FROM grp.source_ref
          OR v_payload->>'source_system' IS DISTINCT FROM fact.source_system
          OR v_payload->>'source_authority' IS DISTINCT FROM fact.source_authority
          OR (v_payload->>'occurred_at')::timestamptz IS DISTINCT FROM grp.occurred_at
          OR v_payload->'import_receipt' IS DISTINCT FROM ev_receipt
          OR jsonb_typeof(v_payload->'effects') IS DISTINCT FROM 'array'
          OR jsonb_typeof(v_payload->'receivable_bases') IS DISTINCT FROM 'array'
          OR jsonb_typeof(v_payload->'opening_cash_effects') IS DISTINCT FROM 'array'
          OR EXISTS (SELECT 1 FROM mod_billing.allocation_effects x WHERE x.posting_group_id = v_group_id AND x.tenant_id = NEW.tenant_id)
          OR EXISTS (SELECT 1 FROM mod_billing.withholding_discharges x WHERE x.posting_group_id = v_group_id AND x.tenant_id = NEW.tenant_id)
          OR EXISTS (SELECT 1 FROM mod_billing.non_cash_credit_effects x WHERE x.posting_group_id = v_group_id AND x.tenant_id = NEW.tenant_id)
          OR (receipt.receipt_kind = 'import' AND EXISTS (SELECT 1 FROM mod_billing.confirmed_settlements x WHERE x.billing_account_id = grp.billing_account_id AND x.tenant_id = NEW.tenant_id
            AND NOT EXISTS (SELECT 1 FROM mod_billing.posting_groups g
              WHERE g.source_ref = 'settlement:' || x.id::text AND g.group_kind = 'settlement_accepted' AND g.reverses_group_id IS NULL
                AND g.billing_account_id = x.billing_account_id AND g.currency = x.currency AND g.minor_units = x.minor_units
                AND g.source_version > grp.source_version AND g.tenant_id = x.tenant_id)))
        THEN RAISE EXCEPTION 'opening account recognition needs exact V5 documentary receipt and no native issuance or settlement' USING ERRCODE = 'check_violation'; END IF;
        SELECT coalesce(sum(x.amount_delta) FILTER (WHERE x.lane = 'receivable'),0),
          coalesce(sum(x.amount_delta) FILTER (WHERE x.lane = 'available_credit'),0) INTO v_ar,v_cash
          FROM mod_billing.posting_effects x WHERE x.posting_group_id = v_group_id AND x.tenant_id = NEW.tenant_id;
        v_expected := (ev_receipt->'total_receivable'->>'amount')::numeric;
        IF v_expected IS NULL OR v_expected < 0 OR v_expected::text IN ('NaN','Infinity','-Infinity')
          OR receipt.total_residual < 0 OR v_expected + receipt.total_residual <= 0
          OR v_ar <> (CASE WHEN receipt.receipt_kind = 'import' THEN v_expected ELSE -v_expected END)
          OR v_cash <> (CASE WHEN receipt.receipt_kind = 'import' THEN receipt.total_residual ELSE -receipt.total_residual END)
          OR (SELECT count(*) FROM mod_billing.posting_effects x WHERE x.posting_group_id = v_group_id AND x.tenant_id = NEW.tenant_id) <> 2
          OR jsonb_array_length(v_payload->'effects') <> 2
          OR (SELECT count(DISTINCT p->>'lane') FROM jsonb_array_elements(v_payload->'effects') p) <> 2
          OR (SELECT count(DISTINCT x.lane) FROM mod_billing.posting_effects x WHERE x.posting_group_id = v_group_id AND x.tenant_id = NEW.tenant_id) <> 2
          OR EXISTS (SELECT 1 FROM mod_billing.posting_effects x WHERE x.posting_group_id = v_group_id AND x.tenant_id = NEW.tenant_id
              AND (x.billing_account_id <> grp.billing_account_id OR x.currency <> grp.currency OR x.minor_units <> grp.minor_units OR x.lane NOT IN ('receivable','available_credit')))
          OR EXISTS (SELECT 1 FROM jsonb_array_elements(v_payload->'effects') p WHERE NOT EXISTS (
              SELECT 1 FROM mod_billing.posting_effects x WHERE x.posting_group_id = v_group_id AND x.tenant_id = NEW.tenant_id
                AND x.lane = p->>'lane' AND x.amount_delta = (p->'amount_delta'->>'amount')::numeric
                AND x.currency = p->'amount_delta'->>'currency' AND x.minor_units = (p->'amount_delta'->>'minor_units')::integer))
        THEN RAISE EXCEPTION 'opening account recognizes exact residual AR and cash availability only' USING ERRCODE = 'check_violation'; END IF;
        v_principal_id := (CASE WHEN receipt.receipt_kind = 'import' THEN receipt.id ELSE receipt.original_receipt_id END);
        IF receipt.receipt_kind = 'import' THEN
          IF v_payload->>'corrects_posting_group_id' IS NOT NULL
            OR nullif(trim(ev_receipt->'verification'->>'receivable_lifecycle_proof_ref'),'') IS NULL
            OR nullif(trim(ev_receipt->'verification'->>'documentary_tax_mapping_proof_ref'),'') IS NULL
            OR nullif(trim(ev_receipt->'verification'->>'historical_discharge_mapping_proof_ref'),'') IS NULL
          THEN RAISE EXCEPTION 'opening account requires exact documentary, tax and replay mappings' USING ERRCODE = 'check_violation'; END IF;
        ELSE
          SELECT * INTO original FROM mod_billing.opening_import_receipts x WHERE x.id = v_principal_id AND x.tenant_id = NEW.tenant_id;
          ev_original := original.evidence::jsonb;
          IF original.receipt_kind <> 'import' OR ev_original->'basis_ids' IS DISTINCT FROM ev_receipt->'basis_ids'
            OR ev_original->'total_receivable' IS DISTINCT FROM ev_receipt->'total_receivable'
            OR v_payload->>'corrects_posting_group_id' IS DISTINCT FROM original.posting_group_id::text
          THEN RAISE EXCEPTION 'complete opening unwind requires exact original basis and amount' USING ERRCODE = 'check_violation'; END IF;
        END IF;
        IF (SELECT coalesce(sum(x.initial_receivable),0) FROM mod_billing.opening_receivable_bases x WHERE x.receipt_id = v_principal_id AND x.tenant_id = NEW.tenant_id) <> v_expected
          OR (SELECT count(*) FROM mod_billing.opening_receivable_bases x WHERE x.receipt_id = v_principal_id AND x.tenant_id = NEW.tenant_id) <> jsonb_array_length(ev_receipt->'basis_ids')
          OR (SELECT count(*) FROM mod_billing.opening_receivable_bases x WHERE x.receipt_id = v_principal_id AND x.tenant_id = NEW.tenant_id) <> jsonb_array_length(v_payload->'receivable_bases')
          OR EXISTS (SELECT 1 FROM jsonb_array_elements(v_payload->'receivable_bases') p WHERE NOT EXISTS (
              SELECT 1 FROM mod_billing.opening_receivable_bases x WHERE x.receipt_id = v_principal_id AND x.tenant_id = NEW.tenant_id AND x.evidence::jsonb = p))
          OR EXISTS (SELECT 1 FROM mod_billing.opening_receivable_bases x WHERE x.receipt_id = v_principal_id AND x.tenant_id = NEW.tenant_id
              AND (v_payload->'receivable_bases'->(x.sequence-1)) IS DISTINCT FROM x.evidence::jsonb)
          OR (SELECT coalesce(sum(x.residual_amount),0) FROM mod_billing.opening_cash_lots x WHERE x.receipt_id = v_principal_id AND x.tenant_id = NEW.tenant_id) <> receipt.total_residual
          OR (SELECT count(*) FROM mod_billing.opening_cash_lots x WHERE x.receipt_id = v_principal_id AND x.tenant_id = NEW.tenant_id) <> jsonb_array_length(ev_receipt->'lot_ids')
          OR EXISTS (SELECT 1 FROM mod_billing.opening_receivable_bases x WHERE x.receipt_id = v_principal_id AND x.tenant_id = NEW.tenant_id
            AND (ev_receipt->'basis_ids'->>(x.sequence-1)) IS DISTINCT FROM x.id::text)
          OR EXISTS (SELECT 1 FROM mod_billing.opening_cash_lots x WHERE x.receipt_id = v_principal_id AND x.tenant_id = NEW.tenant_id
            AND (ev_receipt->'lot_ids'->>(x.sequence-1)) IS DISTINCT FROM x.id::text)
        THEN RAISE EXCEPTION 'opening account receipt must contain every actual ordered source' USING ERRCODE = 'check_violation'; END IF;
        IF receipt.receipt_kind = 'import' AND (
            (SELECT count(*) FROM mod_billing.opening_receivable_bases x WHERE x.receipt_id = receipt.id AND x.tenant_id = NEW.tenant_id) <>
              (SELECT count(*) FROM jsonb_array_elements(ev_receipt->'manifest'->'receivables') p WHERE p->'partition' = ev_receipt->'partition')
            OR (SELECT count(*) FROM mod_billing.opening_cash_lots x WHERE x.receipt_id = receipt.id AND x.tenant_id = NEW.tenant_id) <>
              (SELECT count(*) FROM jsonb_array_elements(ev_receipt->'manifest'->'cash_lots') p WHERE p->'partition' = ev_receipt->'partition')
        ) THEN RAISE EXCEPTION 'opening principal cannot stage a partial partition' USING ERRCODE = 'check_violation'; END IF;
        IF jsonb_array_length(v_payload->'opening_cash_effects') <>
            (SELECT count(*) FROM mod_billing.opening_cash_effects x WHERE x.posting_group_id = v_group_id AND x.tenant_id = NEW.tenant_id)
          OR EXISTS (SELECT 1 FROM jsonb_array_elements(v_payload->'opening_cash_effects') p WHERE NOT EXISTS (
              SELECT 1 FROM mod_billing.opening_cash_effects x WHERE x.posting_group_id = v_group_id AND x.tenant_id = NEW.tenant_id AND x.evidence::jsonb = p))
          OR EXISTS (SELECT 1 FROM mod_billing.opening_cash_effects x WHERE x.posting_group_id = v_group_id AND x.tenant_id = NEW.tenant_id
              AND (v_payload->'opening_cash_effects'->(x.sequence-1)) IS DISTINCT FROM x.evidence::jsonb)
          OR EXISTS (SELECT 1 FROM mod_billing.opening_cash_lots x WHERE x.receipt_id = v_principal_id AND x.tenant_id = NEW.tenant_id
            AND (receipt.receipt_kind = 'import' OR x.residual_amount > 0)
            AND NOT EXISTS (SELECT 1 FROM mod_billing.opening_cash_effects e WHERE e.lot_id = x.id AND e.posting_group_id = v_group_id AND e.tenant_id = x.tenant_id
                AND e.effect_kind = (CASE WHEN receipt.receipt_kind = 'import' THEN 'recognition' ELSE 'import_unwind' END)
                AND e.amount_delta = (CASE WHEN receipt.receipt_kind = 'import' THEN x.residual_amount ELSE -x.residual_amount END)))
        THEN RAISE EXCEPTION 'opening cash recognition/inverse must cover each actual source exactly' USING ERRCODE = 'check_violation'; END IF;
        IF NOT EXISTS (SELECT 1 FROM public.outbox_events x WHERE x.event_type = 'billing.accounting.fact.v5' AND x.payload::jsonb = v_payload AND x.tenant_id = NEW.tenant_id) THEN
          RAISE EXCEPTION 'opening V5 requires its atomic outbox evidence' USING ERRCODE = 'check_violation'; END IF;
      END IF;
      -- All imported discharges use real current sources. Historical components
      -- are documentary basis evidence and never contribute a second time.
      FOR v_invoice_id IN (
        SELECT x.document_id FROM mod_billing.opening_receivable_bases x WHERE x.posting_group_id = v_group_id AND x.tenant_id = NEW.tenant_id
        UNION SELECT x.document_id FROM mod_billing.allocation_effects x WHERE x.posting_group_id = v_group_id AND x.document_id IS NOT NULL AND x.tenant_id = NEW.tenant_id
        UNION SELECT x.document_id FROM mod_billing.withholding_discharges x WHERE x.posting_group_id = v_group_id AND x.tenant_id = NEW.tenant_id
        UNION SELECT x.document_id FROM mod_billing.non_cash_credit_effects x WHERE x.posting_group_id = v_group_id AND x.document_id IS NOT NULL AND x.tenant_id = NEW.tenant_id
        UNION SELECT x.document_id FROM mod_billing.opening_cash_effects x WHERE x.posting_group_id = v_group_id AND x.document_id IS NOT NULL AND x.tenant_id = NEW.tenant_id
        UNION SELECT x.credits_document_id FROM mod_billing.documents x WHERE x.document_kind = 'credit_note' AND grp.source_ref = 'credit_note:' || x.id::text AND x.tenant_id = NEW.tenant_id
        UNION SELECT x.credits_document_id FROM mod_billing.documents x
          JOIN mod_billing.posting_groups g ON g.id = grp.reverses_group_id AND g.source_ref = 'credit_note:' || x.id::text AND g.tenant_id = x.tenant_id
          WHERE x.document_kind = 'credit_note' AND x.tenant_id = NEW.tenant_id
        UNION SELECT x.document_id FROM mod_billing.opening_receivable_bases x
          JOIN mod_billing.opening_import_receipts r ON r.original_receipt_id = x.receipt_id AND r.tenant_id = x.tenant_id
          WHERE r.posting_group_id = v_group_id AND x.tenant_id = NEW.tenant_id
      ) LOOP
        SELECT * INTO basis FROM mod_billing.opening_receivable_bases x WHERE x.document_id = v_invoice_id AND x.tenant_id = NEW.tenant_id;
        IF basis.id IS NULL THEN CONTINUE; END IF;
        v_expected := mod_billing.opening_invoice_room_at(v_invoice_id, grp.billing_account_id, grp.source_version, NEW.tenant_id);
        SELECT count(*) INTO v_n FROM mod_billing.receivable_exposure_facts_v2 x WHERE x.document_id = v_invoice_id AND x.posting_group_id = v_group_id AND x.tenant_id = NEW.tenant_id;
        SELECT * INTO exposure FROM mod_billing.receivable_exposure_facts_v2 x WHERE x.document_id = v_invoice_id AND x.posting_group_id = v_group_id AND x.tenant_id = NEW.tenant_id;
        IF v_n <> 1 OR exposure.basis_id <> basis.id OR exposure.billing_account_id <> grp.billing_account_id
          OR exposure.source_version <> grp.source_version OR exposure.currency <> grp.currency OR exposure.minor_units <> grp.minor_units
          OR exposure.collectible_receivable <> v_expected
          OR exposure.evidence_digest !~ '^[0-9a-f]{64}$'
          OR exposure.evidence::jsonb->'scope' IS DISTINCT FROM jsonb_build_object('tenant_id', NEW.tenant_id::text)
          OR exposure.evidence::jsonb->>'basis_id' IS DISTINCT FROM basis.id::text
          OR exposure.evidence::jsonb->>'document_id' IS DISTINCT FROM v_invoice_id::text
          OR exposure.evidence::jsonb->>'billing_account_id' IS DISTINCT FROM grp.billing_account_id::text
          OR exposure.evidence::jsonb->>'posting_group_watermark' IS DISTINCT FROM grp.id::text
          OR (exposure.evidence::jsonb->>'source_version')::bigint IS DISTINCT FROM grp.source_version
          OR (exposure.evidence::jsonb->'collectible_receivable'->>'amount')::numeric IS DISTINCT FROM v_expected
          OR exposure.evidence::jsonb->'collectible_receivable'->>'currency' IS DISTINCT FROM grp.currency
          OR (exposure.evidence::jsonb->'collectible_receivable'->>'minor_units')::integer IS DISTINCT FROM grp.minor_units
          OR exposure.evidence::jsonb->>'source_owner' IS DISTINCT FROM 'dotmac-billing'
          OR exposure.evidence::jsonb->>'source_authority' IS DISTINCT FROM 'internal'
          OR exposure.evidence::jsonb->>'projection_mode' IS DISTINCT FROM 'authoritative'
          OR exposure.evidence::jsonb->>'derived_from' IS DISTINCT FROM 'posting_groups'
          OR exposure.evidence::jsonb->>'completeness' IS DISTINCT FROM 'complete'
          OR exposure.evidence::jsonb->'collection' IS DISTINCT FROM basis.evidence::jsonb->'source'->'collection'
          OR NOT EXISTS (SELECT 1 FROM public.outbox_events x WHERE x.event_type = 'billing.receivable.exposure.v2' AND x.payload::jsonb = exposure.evidence::jsonb AND x.tenant_id = NEW.tenant_id)
        THEN RAISE EXCEPTION 'imported exposure must match exact immutable source-version backing' USING ERRCODE = 'check_violation'; END IF;
      END LOOP;
      FOR basis IN SELECT * FROM mod_billing.opening_receivable_bases x WHERE x.posting_group_id = v_group_id AND x.tenant_id = NEW.tenant_id LOOP
        IF EXISTS (SELECT 1 FROM jsonb_array_elements(basis.evidence::jsonb->'source'->'historical_discharges') d,
            jsonb_array_elements(d->'replay_bindings') b WHERE NOT EXISTS (
              SELECT 1 FROM mod_billing.opening_historical_discharge_claims x WHERE x.operation = b->>'operation'
                AND x.source_owner = b->>'source_owner' AND x.source_ref = b->>'source_ref'
                AND x.evidence_digest = b->>'evidence_digest' AND x.tenant_id = basis.tenant_id)) THEN
          RAISE EXCEPTION 'opening history requires every permanent replay binding' USING ERRCODE = 'check_violation';
        END IF;
      END LOOP;
      RETURN NEW;
    END;
    $function$"""

_RUN_PLATFORM_OPENING_ACCOUNT = r"""CREATE OR REPLACE FUNCTION mod_billing.run_platform_opening_account_check()
 RETURNS trigger
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO pg_catalog, pg_temp
AS $function$
    DECLARE v_group_id uuid; grp record; fact record; receipt record; original record; basis record; exposure record; ev_receipt jsonb; ev_original jsonb;
            v_payload jsonb; v_ar numeric; v_cash numeric; v_expected numeric; v_invoice_id uuid; v_n bigint;
            v_principal_id uuid; v_owner text; v_correlation text;
    BEGIN
      DELETE FROM mod_billing.platform_opening_check_queue q WHERE q.txid = NEW.txid AND q.kind = NEW.kind AND q.group_id = NEW.group_id;
      v_group_id := NEW.group_id;
      SELECT * INTO grp FROM mod_billing.platform_posting_groups x WHERE x.id = v_group_id;
      PERFORM 1 FROM mod_billing.platform_billing_accounts x WHERE x.id = grp.billing_account_id FOR UPDATE;
      IF grp.group_kind IN ('opening_account_imported','opening_account_import_reversed') THEN
        SELECT count(*) INTO v_n FROM mod_billing.platform_accounting_facts x WHERE x.posting_group_id = v_group_id;
        SELECT * INTO fact FROM mod_billing.platform_accounting_facts x WHERE x.posting_group_id = v_group_id AND x.fact_version = 5;
        SELECT * INTO receipt FROM mod_billing.platform_opening_import_receipts x WHERE x.posting_group_id = v_group_id;
        ev_receipt := receipt.evidence::jsonb;
        v_payload := fact.fact_payload::jsonb;
        IF v_n <> 1 OR fact.id IS NULL OR receipt.id IS NULL OR grp.reverses_group_id IS NOT NULL
          OR fact.effect_kind <> grp.group_kind OR fact.source_system <> 'dotmac-billing' OR fact.source_authority <> 'internal'
          OR fact.fact_digest !~ '^[0-9a-f]{64}$' OR fact.occurred_at <> grp.occurred_at
          OR v_payload->'scope' IS DISTINCT FROM '{}'::jsonb
          OR v_payload->>'fact_id' IS DISTINCT FROM fact.id::text OR (v_payload->>'fact_version')::integer IS DISTINCT FROM 5
          OR v_payload->>'billing_account_id' IS DISTINCT FROM grp.billing_account_id::text
          OR v_payload->>'posting_group_id' IS DISTINCT FROM grp.id::text
          OR v_payload->>'effect_kind' IS DISTINCT FROM grp.group_kind
          OR v_payload->>'source_ref' IS DISTINCT FROM grp.source_ref
          OR v_payload->>'source_system' IS DISTINCT FROM fact.source_system
          OR v_payload->>'source_authority' IS DISTINCT FROM fact.source_authority
          OR (v_payload->>'occurred_at')::timestamptz IS DISTINCT FROM grp.occurred_at
          OR v_payload->'import_receipt' IS DISTINCT FROM ev_receipt
          OR jsonb_typeof(v_payload->'effects') IS DISTINCT FROM 'array'
          OR jsonb_typeof(v_payload->'receivable_bases') IS DISTINCT FROM 'array'
          OR jsonb_typeof(v_payload->'opening_cash_effects') IS DISTINCT FROM 'array'
          OR EXISTS (SELECT 1 FROM mod_billing.platform_allocation_effects x WHERE x.posting_group_id = v_group_id)
          OR EXISTS (SELECT 1 FROM mod_billing.platform_withholding_discharges x WHERE x.posting_group_id = v_group_id)
          OR EXISTS (SELECT 1 FROM mod_billing.platform_non_cash_credit_effects x WHERE x.posting_group_id = v_group_id)
          OR (receipt.receipt_kind = 'import' AND EXISTS (SELECT 1 FROM mod_billing.platform_confirmed_settlements x WHERE x.billing_account_id = grp.billing_account_id
            AND NOT EXISTS (SELECT 1 FROM mod_billing.platform_posting_groups g
              WHERE g.source_ref = 'settlement:' || x.id::text AND g.group_kind = 'settlement_accepted' AND g.reverses_group_id IS NULL
                AND g.billing_account_id = x.billing_account_id AND g.currency = x.currency AND g.minor_units = x.minor_units
                AND g.source_version > grp.source_version )))
        THEN RAISE EXCEPTION 'opening account recognition needs exact V5 documentary receipt and no native issuance or settlement' USING ERRCODE = 'check_violation'; END IF;
        SELECT coalesce(sum(x.amount_delta) FILTER (WHERE x.lane = 'receivable'),0),
          coalesce(sum(x.amount_delta) FILTER (WHERE x.lane = 'available_credit'),0) INTO v_ar,v_cash
          FROM mod_billing.platform_posting_effects x WHERE x.posting_group_id = v_group_id;
        v_expected := (ev_receipt->'total_receivable'->>'amount')::numeric;
        IF v_expected IS NULL OR v_expected < 0 OR v_expected::text IN ('NaN','Infinity','-Infinity')
          OR receipt.total_residual < 0 OR v_expected + receipt.total_residual <= 0
          OR v_ar <> (CASE WHEN receipt.receipt_kind = 'import' THEN v_expected ELSE -v_expected END)
          OR v_cash <> (CASE WHEN receipt.receipt_kind = 'import' THEN receipt.total_residual ELSE -receipt.total_residual END)
          OR (SELECT count(*) FROM mod_billing.platform_posting_effects x WHERE x.posting_group_id = v_group_id) <> 2
          OR jsonb_array_length(v_payload->'effects') <> 2
          OR (SELECT count(DISTINCT p->>'lane') FROM jsonb_array_elements(v_payload->'effects') p) <> 2
          OR (SELECT count(DISTINCT x.lane) FROM mod_billing.platform_posting_effects x WHERE x.posting_group_id = v_group_id) <> 2
          OR EXISTS (SELECT 1 FROM mod_billing.platform_posting_effects x WHERE x.posting_group_id = v_group_id
              AND (x.billing_account_id <> grp.billing_account_id OR x.currency <> grp.currency OR x.minor_units <> grp.minor_units OR x.lane NOT IN ('receivable','available_credit')))
          OR EXISTS (SELECT 1 FROM jsonb_array_elements(v_payload->'effects') p WHERE NOT EXISTS (
              SELECT 1 FROM mod_billing.platform_posting_effects x WHERE x.posting_group_id = v_group_id
                AND x.lane = p->>'lane' AND x.amount_delta = (p->'amount_delta'->>'amount')::numeric
                AND x.currency = p->'amount_delta'->>'currency' AND x.minor_units = (p->'amount_delta'->>'minor_units')::integer))
        THEN RAISE EXCEPTION 'opening account recognizes exact residual AR and cash availability only' USING ERRCODE = 'check_violation'; END IF;
        v_principal_id := (CASE WHEN receipt.receipt_kind = 'import' THEN receipt.id ELSE receipt.original_receipt_id END);
        IF receipt.receipt_kind = 'import' THEN
          IF v_payload->>'corrects_posting_group_id' IS NOT NULL
            OR nullif(trim(ev_receipt->'verification'->>'receivable_lifecycle_proof_ref'),'') IS NULL
            OR nullif(trim(ev_receipt->'verification'->>'documentary_tax_mapping_proof_ref'),'') IS NULL
            OR nullif(trim(ev_receipt->'verification'->>'historical_discharge_mapping_proof_ref'),'') IS NULL
          THEN RAISE EXCEPTION 'opening account requires exact documentary, tax and replay mappings' USING ERRCODE = 'check_violation'; END IF;
        ELSE
          SELECT * INTO original FROM mod_billing.platform_opening_import_receipts x WHERE x.id = v_principal_id;
          ev_original := original.evidence::jsonb;
          IF original.receipt_kind <> 'import' OR ev_original->'basis_ids' IS DISTINCT FROM ev_receipt->'basis_ids'
            OR ev_original->'total_receivable' IS DISTINCT FROM ev_receipt->'total_receivable'
            OR v_payload->>'corrects_posting_group_id' IS DISTINCT FROM original.posting_group_id::text
          THEN RAISE EXCEPTION 'complete opening unwind requires exact original basis and amount' USING ERRCODE = 'check_violation'; END IF;
        END IF;
        IF (SELECT coalesce(sum(x.initial_receivable),0) FROM mod_billing.platform_opening_receivable_bases x WHERE x.receipt_id = v_principal_id) <> v_expected
          OR (SELECT count(*) FROM mod_billing.platform_opening_receivable_bases x WHERE x.receipt_id = v_principal_id) <> jsonb_array_length(ev_receipt->'basis_ids')
          OR (SELECT count(*) FROM mod_billing.platform_opening_receivable_bases x WHERE x.receipt_id = v_principal_id) <> jsonb_array_length(v_payload->'receivable_bases')
          OR EXISTS (SELECT 1 FROM jsonb_array_elements(v_payload->'receivable_bases') p WHERE NOT EXISTS (
              SELECT 1 FROM mod_billing.platform_opening_receivable_bases x WHERE x.receipt_id = v_principal_id AND x.evidence::jsonb = p))
          OR EXISTS (SELECT 1 FROM mod_billing.platform_opening_receivable_bases x WHERE x.receipt_id = v_principal_id
              AND (v_payload->'receivable_bases'->(x.sequence-1)) IS DISTINCT FROM x.evidence::jsonb)
          OR (SELECT coalesce(sum(x.residual_amount),0) FROM mod_billing.platform_opening_cash_lots x WHERE x.receipt_id = v_principal_id) <> receipt.total_residual
          OR (SELECT count(*) FROM mod_billing.platform_opening_cash_lots x WHERE x.receipt_id = v_principal_id) <> jsonb_array_length(ev_receipt->'lot_ids')
          OR EXISTS (SELECT 1 FROM mod_billing.platform_opening_receivable_bases x WHERE x.receipt_id = v_principal_id
            AND (ev_receipt->'basis_ids'->>(x.sequence-1)) IS DISTINCT FROM x.id::text)
          OR EXISTS (SELECT 1 FROM mod_billing.platform_opening_cash_lots x WHERE x.receipt_id = v_principal_id
            AND (ev_receipt->'lot_ids'->>(x.sequence-1)) IS DISTINCT FROM x.id::text)
        THEN RAISE EXCEPTION 'opening account receipt must contain every actual ordered source' USING ERRCODE = 'check_violation'; END IF;
        IF receipt.receipt_kind = 'import' AND (
            (SELECT count(*) FROM mod_billing.platform_opening_receivable_bases x WHERE x.receipt_id = receipt.id) <>
              (SELECT count(*) FROM jsonb_array_elements(ev_receipt->'manifest'->'receivables') p WHERE p->'partition' = ev_receipt->'partition')
            OR (SELECT count(*) FROM mod_billing.platform_opening_cash_lots x WHERE x.receipt_id = receipt.id) <>
              (SELECT count(*) FROM jsonb_array_elements(ev_receipt->'manifest'->'cash_lots') p WHERE p->'partition' = ev_receipt->'partition')
        ) THEN RAISE EXCEPTION 'opening principal cannot stage a partial partition' USING ERRCODE = 'check_violation'; END IF;
        IF jsonb_array_length(v_payload->'opening_cash_effects') <>
            (SELECT count(*) FROM mod_billing.platform_opening_cash_effects x WHERE x.posting_group_id = v_group_id)
          OR EXISTS (SELECT 1 FROM jsonb_array_elements(v_payload->'opening_cash_effects') p WHERE NOT EXISTS (
              SELECT 1 FROM mod_billing.platform_opening_cash_effects x WHERE x.posting_group_id = v_group_id AND x.evidence::jsonb = p))
          OR EXISTS (SELECT 1 FROM mod_billing.platform_opening_cash_effects x WHERE x.posting_group_id = v_group_id
              AND (v_payload->'opening_cash_effects'->(x.sequence-1)) IS DISTINCT FROM x.evidence::jsonb)
          OR EXISTS (SELECT 1 FROM mod_billing.platform_opening_cash_lots x WHERE x.receipt_id = v_principal_id
            AND (receipt.receipt_kind = 'import' OR x.residual_amount > 0)
            AND NOT EXISTS (SELECT 1 FROM mod_billing.platform_opening_cash_effects e WHERE e.lot_id = x.id AND e.posting_group_id = v_group_id
                AND e.effect_kind = (CASE WHEN receipt.receipt_kind = 'import' THEN 'recognition' ELSE 'import_unwind' END)
                AND e.amount_delta = (CASE WHEN receipt.receipt_kind = 'import' THEN x.residual_amount ELSE -x.residual_amount END)))
        THEN RAISE EXCEPTION 'opening cash recognition/inverse must cover each actual source exactly' USING ERRCODE = 'check_violation'; END IF;
        IF NOT EXISTS (SELECT 1 FROM public.platform_outbox_events x WHERE x.event_type = 'billing.accounting.fact.v5' AND x.payload::jsonb = v_payload) THEN
          RAISE EXCEPTION 'opening V5 requires its atomic outbox evidence' USING ERRCODE = 'check_violation'; END IF;
      END IF;
      -- All imported discharges use real current sources. Historical components
      -- are documentary basis evidence and never contribute a second time.
      FOR v_invoice_id IN (
        SELECT x.document_id FROM mod_billing.platform_opening_receivable_bases x WHERE x.posting_group_id = v_group_id
        UNION SELECT x.document_id FROM mod_billing.platform_allocation_effects x WHERE x.posting_group_id = v_group_id AND x.document_id IS NOT NULL
        UNION SELECT x.document_id FROM mod_billing.platform_withholding_discharges x WHERE x.posting_group_id = v_group_id
        UNION SELECT x.document_id FROM mod_billing.platform_non_cash_credit_effects x WHERE x.posting_group_id = v_group_id AND x.document_id IS NOT NULL
        UNION SELECT x.document_id FROM mod_billing.platform_opening_cash_effects x WHERE x.posting_group_id = v_group_id AND x.document_id IS NOT NULL
        UNION SELECT x.credits_document_id FROM mod_billing.platform_documents x WHERE x.document_kind = 'credit_note' AND grp.source_ref = 'credit_note:' || x.id::text
        UNION SELECT x.credits_document_id FROM mod_billing.platform_documents x
          JOIN mod_billing.platform_posting_groups g ON g.id = grp.reverses_group_id AND g.source_ref = 'credit_note:' || x.id::text
          WHERE x.document_kind = 'credit_note'
        UNION SELECT x.document_id FROM mod_billing.platform_opening_receivable_bases x
          JOIN mod_billing.platform_opening_import_receipts r ON r.original_receipt_id = x.receipt_id
          WHERE r.posting_group_id = v_group_id
      ) LOOP
        SELECT * INTO basis FROM mod_billing.platform_opening_receivable_bases x WHERE x.document_id = v_invoice_id;
        IF basis.id IS NULL THEN CONTINUE; END IF;
        v_expected := mod_billing.opening_platform_invoice_room_at(v_invoice_id, grp.billing_account_id, grp.source_version);
        SELECT count(*) INTO v_n FROM mod_billing.platform_receivable_exposure_facts_v2 x WHERE x.document_id = v_invoice_id AND x.posting_group_id = v_group_id;
        SELECT * INTO exposure FROM mod_billing.platform_receivable_exposure_facts_v2 x WHERE x.document_id = v_invoice_id AND x.posting_group_id = v_group_id;
        IF v_n <> 1 OR exposure.basis_id <> basis.id OR exposure.billing_account_id <> grp.billing_account_id
          OR exposure.source_version <> grp.source_version OR exposure.currency <> grp.currency OR exposure.minor_units <> grp.minor_units
          OR exposure.collectible_receivable <> v_expected
          OR exposure.evidence_digest !~ '^[0-9a-f]{64}$'
          OR exposure.evidence::jsonb->'scope' IS DISTINCT FROM '{}'::jsonb
          OR exposure.evidence::jsonb->>'basis_id' IS DISTINCT FROM basis.id::text
          OR exposure.evidence::jsonb->>'document_id' IS DISTINCT FROM v_invoice_id::text
          OR exposure.evidence::jsonb->>'billing_account_id' IS DISTINCT FROM grp.billing_account_id::text
          OR exposure.evidence::jsonb->>'posting_group_watermark' IS DISTINCT FROM grp.id::text
          OR (exposure.evidence::jsonb->>'source_version')::bigint IS DISTINCT FROM grp.source_version
          OR (exposure.evidence::jsonb->'collectible_receivable'->>'amount')::numeric IS DISTINCT FROM v_expected
          OR exposure.evidence::jsonb->'collectible_receivable'->>'currency' IS DISTINCT FROM grp.currency
          OR (exposure.evidence::jsonb->'collectible_receivable'->>'minor_units')::integer IS DISTINCT FROM grp.minor_units
          OR exposure.evidence::jsonb->>'source_owner' IS DISTINCT FROM 'dotmac-billing'
          OR exposure.evidence::jsonb->>'source_authority' IS DISTINCT FROM 'internal'
          OR exposure.evidence::jsonb->>'projection_mode' IS DISTINCT FROM 'authoritative'
          OR exposure.evidence::jsonb->>'derived_from' IS DISTINCT FROM 'posting_groups'
          OR exposure.evidence::jsonb->>'completeness' IS DISTINCT FROM 'complete'
          OR exposure.evidence::jsonb->'collection' IS DISTINCT FROM basis.evidence::jsonb->'source'->'collection'
          OR NOT EXISTS (SELECT 1 FROM public.platform_outbox_events x WHERE x.event_type = 'billing.receivable.exposure.v2' AND x.payload::jsonb = exposure.evidence::jsonb)
        THEN RAISE EXCEPTION 'imported exposure must match exact immutable source-version backing' USING ERRCODE = 'check_violation'; END IF;
      END LOOP;
      FOR basis IN SELECT * FROM mod_billing.platform_opening_receivable_bases x WHERE x.posting_group_id = v_group_id LOOP
        IF EXISTS (SELECT 1 FROM jsonb_array_elements(basis.evidence::jsonb->'source'->'historical_discharges') d,
            jsonb_array_elements(d->'replay_bindings') b WHERE NOT EXISTS (
              SELECT 1 FROM mod_billing.platform_opening_historical_discharge_claims x WHERE x.operation = b->>'operation'
                AND x.source_owner = b->>'source_owner' AND x.source_ref = b->>'source_ref'
                AND x.evidence_digest = b->>'evidence_digest')) THEN
          RAISE EXCEPTION 'opening history requires every permanent replay binding' USING ERRCODE = 'check_violation';
        END IF;
      END LOOP;
      RETURN NEW;
    END;
    $function$"""

_RUN_OPENING_POSTING = r"""CREATE OR REPLACE FUNCTION mod_billing.run_opening_posting_check()
 RETURNS trigger
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO pg_catalog, pg_temp
AS $function$
    DECLARE group_id uuid; grp record; fact record; receipt record; original record; ev_receipt jsonb;
            expected_v4_payload jsonb; cash numeric; ar numeric; ordinary_count bigint; opening_count bigint; n bigint;
            invoice_id uuid; expected_room numeric; affected_count bigint;
    BEGIN
      DELETE FROM mod_billing.opening_check_queue q WHERE q.txid = NEW.txid AND q.kind = NEW.kind AND q.group_id = NEW.group_id AND q.tenant_id = NEW.tenant_id;
      group_id := NEW.group_id;
      SELECT * INTO grp FROM mod_billing.posting_groups x WHERE x.id = group_id AND x.tenant_id = NEW.tenant_id;
      IF grp.group_kind NOT IN ('opening_cash_imported', 'opening_cash_applied', 'cash_credit_draw_reversed',
          'opening_cash_refunded', 'opening_cash_refund_corrected', 'opening_cash_import_reversed') THEN RETURN NEW; END IF;
      PERFORM 1 FROM mod_billing.billing_accounts x WHERE x.id = grp.billing_account_id AND x.tenant_id = NEW.tenant_id FOR UPDATE;
      SELECT count(*) INTO n FROM mod_billing.accounting_facts x WHERE x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id;
      SELECT * INTO fact FROM mod_billing.accounting_facts x WHERE x.posting_group_id = group_id AND x.fact_version = 4 AND x.tenant_id = NEW.tenant_id;
      expected_v4_payload := fact.fact_payload::jsonb;
      IF grp.id IS NULL OR grp.reverses_group_id IS NOT NULL OR n <> 1 OR fact.id IS NULL
        OR fact.source_authority <> 'internal' OR fact.source_system <> 'dotmac-billing' OR fact.effect_kind <> grp.group_kind
        OR fact.occurred_at <> grp.occurred_at OR fact.fact_digest !~ '^[0-9a-f]{64}$'
        OR (expected_v4_payload->'scope'->>'tenant_id') IS DISTINCT FROM NEW.tenant_id::text
        OR (expected_v4_payload->>'fact_id') IS DISTINCT FROM fact.id::text OR (expected_v4_payload->>'fact_version')::integer IS DISTINCT FROM 4
        OR (expected_v4_payload->>'billing_account_id') IS DISTINCT FROM grp.billing_account_id::text
        OR (expected_v4_payload->>'posting_group_id') IS DISTINCT FROM grp.id::text
        OR (expected_v4_payload->>'effect_kind') IS DISTINCT FROM grp.group_kind
        OR (expected_v4_payload->>'source_system') IS DISTINCT FROM 'dotmac-billing'
        OR (expected_v4_payload->>'source_authority') IS DISTINCT FROM 'internal'
        OR (expected_v4_payload->>'source_ref') IS DISTINCT FROM grp.source_ref
        OR (expected_v4_payload->>'occurred_at')::timestamptz IS DISTINCT FROM grp.occurred_at
        OR jsonb_typeof(expected_v4_payload->'effects') IS DISTINCT FROM 'array'
        OR jsonb_typeof(expected_v4_payload->'settlement_allocations') IS DISTINCT FROM 'array'
        OR jsonb_typeof(expected_v4_payload->'opening_cash_effects') IS DISTINCT FROM 'array'
        OR jsonb_typeof(expected_v4_payload->'cash_source_order') IS DISTINCT FROM 'array'
      THEN RAISE EXCEPTION 'opening posting requires its exact source-bound V4 fact' USING ERRCODE = 'check_violation'; END IF;
      SELECT coalesce(sum(x.amount_delta), 0), count(*) INTO cash, opening_count
        FROM mod_billing.opening_cash_effects x WHERE x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id;
      SELECT coalesce(sum(x.amount_delta), 0) INTO ar FROM mod_billing.opening_cash_effects x
        WHERE x.posting_group_id = group_id AND x.document_id IS NOT NULL AND x.tenant_id = NEW.tenant_id;
      cash := cash - (SELECT coalesce(sum(x.amount_delta), 0) FROM mod_billing.allocation_effects x WHERE x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id);
      ar := ar - (SELECT coalesce(sum(x.amount_delta), 0) FROM mod_billing.allocation_effects x WHERE x.posting_group_id = group_id AND x.document_id IS NOT NULL AND x.tenant_id = NEW.tenant_id);
      SELECT count(*) INTO ordinary_count FROM mod_billing.allocation_effects x WHERE x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id;
      IF cash = 0 OR (grp.group_kind IN ('opening_cash_applied', 'opening_cash_refunded', 'opening_cash_import_reversed') AND cash >= 0)
        OR (grp.group_kind IN ('opening_cash_imported', 'cash_credit_draw_reversed', 'opening_cash_refund_corrected') AND cash <= 0)
        OR (SELECT count(*) FROM mod_billing.posting_effects x WHERE x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id) <> (CASE WHEN ar = 0 THEN 1 ELSE 2 END)
        OR NOT EXISTS (SELECT 1 FROM mod_billing.posting_effects x WHERE x.posting_group_id = group_id AND x.lane = 'available_credit' AND x.amount_delta = cash AND x.currency = grp.currency AND x.minor_units = grp.minor_units AND x.billing_account_id = grp.billing_account_id AND x.tenant_id = NEW.tenant_id)
        OR (ar <> 0 AND NOT EXISTS (SELECT 1 FROM mod_billing.posting_effects x WHERE x.posting_group_id = group_id AND x.lane = 'receivable' AND x.amount_delta = ar AND x.currency = grp.currency AND x.minor_units = grp.minor_units AND x.billing_account_id = grp.billing_account_id AND x.tenant_id = NEW.tenant_id))
        OR EXISTS (SELECT 1 FROM mod_billing.posting_effects x WHERE x.posting_group_id = group_id AND x.lane NOT IN ('receivable', 'available_credit') AND x.tenant_id = NEW.tenant_id)
        OR EXISTS (SELECT 1 FROM mod_billing.withholding_discharges x WHERE x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id)
        OR EXISTS (SELECT 1 FROM mod_billing.non_cash_credit_effects x WHERE x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id)
        OR jsonb_array_length(expected_v4_payload->'effects') <> (CASE WHEN ar = 0 THEN 1 ELSE 2 END)
        OR EXISTS (SELECT 1 FROM jsonb_array_elements(expected_v4_payload->'effects') p WHERE NOT EXISTS (
            SELECT 1 FROM mod_billing.posting_effects x WHERE x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id
              AND x.lane = p->>'lane' AND x.amount_delta = (p->'amount_delta'->>'amount')::numeric
              AND x.currency = p->'amount_delta'->>'currency' AND x.minor_units = (p->'amount_delta'->>'minor_units')::integer))
        OR jsonb_array_length(expected_v4_payload->'opening_cash_effects') <> opening_count
        OR EXISTS (SELECT 1 FROM jsonb_array_elements(expected_v4_payload->'opening_cash_effects') p WHERE NOT EXISTS (
            SELECT 1 FROM mod_billing.opening_cash_effects x WHERE x.id = (p->>'effect_id')::uuid AND x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id AND x.evidence::jsonb = p))
        OR EXISTS (SELECT 1 FROM mod_billing.opening_cash_effects x WHERE x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id
            AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(expected_v4_payload->'opening_cash_effects') p WHERE (p->>'effect_id')::uuid = x.id))
        OR jsonb_array_length(expected_v4_payload->'settlement_allocations') <> ordinary_count
        OR EXISTS (SELECT 1 FROM jsonb_array_elements(expected_v4_payload->'settlement_allocations') p WHERE NOT EXISTS (
            SELECT 1 FROM mod_billing.allocation_effects x WHERE x.id = (p->>'allocation_effect_id')::uuid AND x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id
              AND (p->'allocation'->>'settlement_id') IS NOT DISTINCT FROM x.settlement_id::text
              AND (p->'allocation'->>'document_id') IS NOT DISTINCT FROM x.document_id::text
              AND (p->'allocation'->>'effect_kind') IS NOT DISTINCT FROM x.effect_kind
              AND (p->'allocation'->>'offsets_allocation_id') IS NOT DISTINCT FROM x.offsets_allocation_id::text
              AND (p->'allocation'->'amount_delta'->>'amount')::numeric = x.amount_delta
              AND (p->'allocation'->'amount_delta'->>'currency') = x.currency
              AND (p->'allocation'->'amount_delta'->>'minor_units')::integer = x.minor_units))
        OR EXISTS (SELECT 1 FROM mod_billing.allocation_effects x WHERE x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id
            AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(expected_v4_payload->'settlement_allocations') p WHERE (p->>'allocation_effect_id')::uuid = x.id))
      THEN RAISE EXCEPTION 'opening V4 must exactly represent every posting and concrete source effect' USING ERRCODE = 'check_violation'; END IF;
      IF jsonb_array_length(expected_v4_payload->'cash_source_order') <> ordinary_count + opening_count
        OR EXISTS (SELECT 1 FROM jsonb_array_elements(expected_v4_payload->'cash_source_order') WITH ORDINALITY p(value, ordinality)
            WHERE (p.value->>'sequence')::bigint IS DISTINCT FROM p.ordinality
              OR ((p.value->>'allocation_effect_id') IS NULL) = ((p.value->>'opening_effect_id') IS NULL)
              OR (p.value->>'allocation_effect_id' IS NOT NULL AND NOT EXISTS (
                  SELECT 1 FROM mod_billing.allocation_effects x WHERE x.id = (p.value->>'allocation_effect_id')::uuid AND x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id))
              OR (p.value->>'opening_effect_id' IS NOT NULL AND NOT EXISTS (
                  SELECT 1 FROM mod_billing.opening_cash_effects x WHERE x.id = (p.value->>'opening_effect_id')::uuid AND x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id)))
        OR EXISTS (SELECT 1 FROM jsonb_array_elements(expected_v4_payload->'cash_source_order') p
            GROUP BY p->>'allocation_effect_id', p->>'opening_effect_id' HAVING count(*) <> 1)
      THEN RAISE EXCEPTION 'V4 source ordering must bind each actual source effect once' USING ERRCODE = 'check_violation'; END IF;
      IF grp.group_kind IN ('opening_cash_imported', 'opening_cash_import_reversed') THEN
        SELECT count(*) INTO n FROM mod_billing.opening_import_receipts x WHERE x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id;
        SELECT * INTO receipt FROM mod_billing.opening_import_receipts x WHERE x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id;
        ev_receipt := receipt.evidence::jsonb;
        IF n <> 1 OR expected_v4_payload->'import_receipt' IS DISTINCT FROM ev_receipt OR ordinary_count <> 0
          OR ar <> 0 OR abs(cash) <> receipt.total_residual THEN
            RAISE EXCEPTION 'opening recognition/unwind requires its exact receipt and no new cash settlement or invoice' USING ERRCODE = 'check_violation';
        END IF;
        IF grp.group_kind = 'opening_cash_imported' THEN
          IF receipt.receipt_kind <> 'import'
            OR (SELECT coalesce(sum(x.residual_amount), 0) FROM mod_billing.opening_cash_lots x WHERE x.receipt_id = receipt.id AND x.tenant_id = NEW.tenant_id) <> receipt.total_residual
            OR (SELECT count(*) FROM mod_billing.opening_cash_lots x WHERE x.receipt_id = receipt.id AND x.tenant_id = NEW.tenant_id) <> jsonb_array_length(ev_receipt->'lot_ids')
            OR (SELECT count(*) FROM mod_billing.opening_cash_lots x WHERE x.receipt_id = receipt.id AND x.tenant_id = NEW.tenant_id) <> (SELECT count(*) FROM jsonb_array_elements(ev_receipt->'manifest'->'cash_lots') p WHERE p->'partition' = ev_receipt->'partition')
            OR EXISTS (SELECT 1 FROM mod_billing.opening_cash_lots x WHERE x.receipt_id = receipt.id AND x.tenant_id = NEW.tenant_id
                AND ((ev_receipt->'lot_ids'->>(x.sequence - 1)) IS DISTINCT FROM x.id::text
                    OR NOT EXISTS (SELECT 1 FROM mod_billing.opening_cash_effects e WHERE e.lot_id = x.id AND e.posting_group_id = group_id AND e.tenant_id = x.tenant_id AND e.effect_kind = 'recognition' AND e.amount_delta = x.residual_amount)))
            OR opening_count <> jsonb_array_length(ev_receipt->'lot_ids') THEN
              RAISE EXCEPTION 'opening import must represent every ordered selected lot exactly' USING ERRCODE = 'check_violation';
          END IF;
        ELSE
          IF receipt.receipt_kind <> 'unwind' OR (expected_v4_payload->>'corrects_posting_group_id') IS DISTINCT FROM (ev_receipt->'verification'->>'original_posting_group_id')
            OR EXISTS (SELECT 1 FROM mod_billing.opening_cash_lots x WHERE x.receipt_id = receipt.original_receipt_id AND x.tenant_id = NEW.tenant_id AND x.residual_amount > 0
                AND NOT EXISTS (SELECT 1 FROM mod_billing.opening_cash_effects e WHERE e.lot_id = x.id AND e.posting_group_id = group_id AND e.tenant_id = x.tenant_id AND e.effect_kind = 'import_unwind' AND e.amount_delta = -x.residual_amount))
            OR opening_count <> (SELECT count(*) FROM mod_billing.opening_cash_lots x WHERE x.receipt_id = receipt.original_receipt_id AND x.residual_amount > 0 AND x.tenant_id = NEW.tenant_id) THEN
              RAISE EXCEPTION 'opening unwind must reverse each nonzero principal exactly' USING ERRCODE = 'check_violation';
          END IF;
        END IF;
      ELSE
        IF expected_v4_payload->>'import_receipt' IS NOT NULL
          OR EXISTS (SELECT 1 FROM mod_billing.opening_import_receipts x WHERE x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id)
          OR EXISTS (SELECT 1 FROM mod_billing.opening_cash_lots x WHERE x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id) THEN
            RAISE EXCEPTION 'opening use cannot create new principal or receipts' USING ERRCODE = 'check_violation';
        END IF;
        IF grp.group_kind = 'opening_cash_applied' AND (opening_count = 0 OR ar <> cash
            OR EXISTS (SELECT 1 FROM mod_billing.opening_cash_effects x WHERE x.posting_group_id = group_id AND x.effect_kind <> 'application' AND x.tenant_id = NEW.tenant_id)
            OR EXISTS (SELECT 1 FROM mod_billing.allocation_effects x WHERE x.posting_group_id = group_id AND (x.effect_kind <> 'allocation' OR x.amount_delta <= 0 OR x.offsets_allocation_id IS NOT NULL OR x.document_id IS NULL) AND x.tenant_id = NEW.tenant_id)) THEN
          RAISE EXCEPTION 'opening-bearing draw requires exact positive application sources' USING ERRCODE = 'check_violation';
        END IF;
        IF grp.group_kind = 'cash_credit_draw_reversed' THEN
          SELECT * INTO original FROM mod_billing.posting_groups x WHERE x.id = (expected_v4_payload->>'corrects_posting_group_id')::uuid AND x.tenant_id = NEW.tenant_id;
          IF original.id IS NULL OR original.group_kind <> 'opening_cash_applied' OR original.billing_account_id <> grp.billing_account_id
            OR original.currency <> grp.currency OR original.minor_units <> grp.minor_units OR ar <> cash
            OR EXISTS (SELECT 1 FROM mod_billing.opening_cash_effects x WHERE x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id
                AND (x.effect_kind <> 'application_inverse' OR NOT EXISTS (SELECT 1 FROM mod_billing.opening_cash_effects e WHERE e.id = x.original_effect_id AND e.posting_group_id = original.id AND e.tenant_id = x.tenant_id)))
            OR EXISTS (SELECT 1 FROM mod_billing.allocation_effects x WHERE x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id
                AND (x.effect_kind <> 'reversal' OR x.amount_delta >= 0 OR NOT EXISTS (SELECT 1 FROM mod_billing.allocation_effects e WHERE e.id = x.offsets_allocation_id AND e.posting_group_id = original.id AND e.tenant_id = x.tenant_id))) THEN
              RAISE EXCEPTION 'mixed draw inverse requires both-source concrete original affinity' USING ERRCODE = 'check_violation';
          END IF;
        END IF;
        IF grp.group_kind IN ('opening_cash_refunded', 'opening_cash_refund_corrected') AND (ordinary_count <> 0 OR opening_count <> 1 OR ar <> 0) THEN
          RAISE EXCEPTION 'opening refund/correction has one exact lot and no invoice allocation' USING ERRCODE = 'check_violation';
        END IF;
      END IF;
      SELECT count(*) INTO affected_count FROM (
        SELECT x.document_id FROM mod_billing.opening_cash_effects x WHERE x.posting_group_id = group_id AND x.document_id IS NOT NULL AND x.tenant_id = NEW.tenant_id
        UNION SELECT x.document_id FROM mod_billing.allocation_effects x WHERE x.posting_group_id = group_id AND x.document_id IS NOT NULL AND x.tenant_id = NEW.tenant_id
      ) documents;
      IF (SELECT count(*) FROM mod_billing.receivable_exposure_facts x WHERE x.posting_group_watermark = group_id AND x.tenant_id = NEW.tenant_id)
          + (SELECT count(*) FROM mod_billing.receivable_exposure_facts_v2 x WHERE x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id) <> affected_count THEN
        RAISE EXCEPTION 'opening posting requires one exact exposure per affected invoice' USING ERRCODE = 'check_violation';
      END IF;
      FOR invoice_id IN (
        SELECT x.document_id FROM mod_billing.opening_cash_effects x WHERE x.posting_group_id = group_id AND x.document_id IS NOT NULL AND x.tenant_id = NEW.tenant_id
        UNION SELECT x.document_id FROM mod_billing.allocation_effects x WHERE x.posting_group_id = group_id AND x.document_id IS NOT NULL AND x.tenant_id = NEW.tenant_id
      ) LOOP
        expected_room := mod_billing.opening_invoice_room_at(invoice_id, grp.billing_account_id, grp.source_version, NEW.tenant_id);
        IF expected_room IS NULL OR expected_room < 0 OR NOT EXISTS (
          SELECT 1 FROM mod_billing.receivable_exposure_facts x WHERE x.document_id = invoice_id AND x.posting_group_watermark = group_id AND x.tenant_id = NEW.tenant_id
            AND x.billing_account_id = grp.billing_account_id AND x.source_version = grp.source_version
            AND x.currency = grp.currency AND x.minor_units = grp.minor_units
            AND x.source_authority = 'internal' AND x.projection_mode = 'authoritative'
            AND x.collectible_receivable = expected_room
          UNION ALL SELECT 1 FROM mod_billing.receivable_exposure_facts_v2 x
            WHERE x.document_id = invoice_id AND x.posting_group_id = group_id AND x.tenant_id = NEW.tenant_id
              AND x.billing_account_id = grp.billing_account_id AND x.source_version = grp.source_version
              AND x.currency = grp.currency AND x.minor_units = grp.minor_units
              AND x.collectible_receivable = expected_room
        ) THEN RAISE EXCEPTION 'opening invoice exposure must match exact resolved source room' USING ERRCODE = 'check_violation'; END IF;
      END LOOP;
      IF NOT EXISTS (SELECT 1 FROM public.outbox_events x WHERE x.event_type = 'billing.accounting.fact.v4' AND x.payload::jsonb = expected_v4_payload AND x.tenant_id = NEW.tenant_id) THEN
        RAISE EXCEPTION 'opening V4 requires its atomic outbox evidence' USING ERRCODE = 'check_violation';
      END IF;
      RETURN NEW;
    END;
    $function$"""

_RUN_PLATFORM_OPENING_POSTING = r"""CREATE OR REPLACE FUNCTION mod_billing.run_platform_opening_posting_check()
 RETURNS trigger
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO pg_catalog, pg_temp
AS $function$
    DECLARE group_id uuid; grp record; fact record; receipt record; original record; ev_receipt jsonb;
            expected_v4_payload jsonb; cash numeric; ar numeric; ordinary_count bigint; opening_count bigint; n bigint;
            invoice_id uuid; expected_room numeric; affected_count bigint;
    BEGIN
      DELETE FROM mod_billing.platform_opening_check_queue q WHERE q.txid = NEW.txid AND q.kind = NEW.kind AND q.group_id = NEW.group_id;
      group_id := NEW.group_id;
      SELECT * INTO grp FROM mod_billing.platform_posting_groups x WHERE x.id = group_id;
      IF grp.group_kind NOT IN ('opening_cash_imported', 'opening_cash_applied', 'cash_credit_draw_reversed',
          'opening_cash_refunded', 'opening_cash_refund_corrected', 'opening_cash_import_reversed') THEN RETURN NEW; END IF;
      PERFORM 1 FROM mod_billing.platform_billing_accounts x WHERE x.id = grp.billing_account_id FOR UPDATE;
      SELECT count(*) INTO n FROM mod_billing.platform_accounting_facts x WHERE x.posting_group_id = group_id;
      SELECT * INTO fact FROM mod_billing.platform_accounting_facts x WHERE x.posting_group_id = group_id AND x.fact_version = 4;
      expected_v4_payload := fact.fact_payload::jsonb;
      IF grp.id IS NULL OR grp.reverses_group_id IS NOT NULL OR n <> 1 OR fact.id IS NULL
        OR fact.source_authority <> 'internal' OR fact.source_system <> 'dotmac-billing' OR fact.effect_kind <> grp.group_kind
        OR fact.occurred_at <> grp.occurred_at OR fact.fact_digest !~ '^[0-9a-f]{64}$'
        OR expected_v4_payload->'scope' IS DISTINCT FROM '{}'::jsonb
        OR (expected_v4_payload->>'fact_id') IS DISTINCT FROM fact.id::text OR (expected_v4_payload->>'fact_version')::integer IS DISTINCT FROM 4
        OR (expected_v4_payload->>'billing_account_id') IS DISTINCT FROM grp.billing_account_id::text
        OR (expected_v4_payload->>'posting_group_id') IS DISTINCT FROM grp.id::text
        OR (expected_v4_payload->>'effect_kind') IS DISTINCT FROM grp.group_kind
        OR (expected_v4_payload->>'source_system') IS DISTINCT FROM 'dotmac-billing'
        OR (expected_v4_payload->>'source_authority') IS DISTINCT FROM 'internal'
        OR (expected_v4_payload->>'source_ref') IS DISTINCT FROM grp.source_ref
        OR (expected_v4_payload->>'occurred_at')::timestamptz IS DISTINCT FROM grp.occurred_at
        OR jsonb_typeof(expected_v4_payload->'effects') IS DISTINCT FROM 'array'
        OR jsonb_typeof(expected_v4_payload->'settlement_allocations') IS DISTINCT FROM 'array'
        OR jsonb_typeof(expected_v4_payload->'opening_cash_effects') IS DISTINCT FROM 'array'
        OR jsonb_typeof(expected_v4_payload->'cash_source_order') IS DISTINCT FROM 'array'
      THEN RAISE EXCEPTION 'opening posting requires its exact source-bound V4 fact' USING ERRCODE = 'check_violation'; END IF;
      SELECT coalesce(sum(x.amount_delta), 0), count(*) INTO cash, opening_count
        FROM mod_billing.platform_opening_cash_effects x WHERE x.posting_group_id = group_id;
      SELECT coalesce(sum(x.amount_delta), 0) INTO ar FROM mod_billing.platform_opening_cash_effects x
        WHERE x.posting_group_id = group_id AND x.document_id IS NOT NULL;
      cash := cash - (SELECT coalesce(sum(x.amount_delta), 0) FROM mod_billing.platform_allocation_effects x WHERE x.posting_group_id = group_id);
      ar := ar - (SELECT coalesce(sum(x.amount_delta), 0) FROM mod_billing.platform_allocation_effects x WHERE x.posting_group_id = group_id AND x.document_id IS NOT NULL);
      SELECT count(*) INTO ordinary_count FROM mod_billing.platform_allocation_effects x WHERE x.posting_group_id = group_id;
      IF cash = 0 OR (grp.group_kind IN ('opening_cash_applied', 'opening_cash_refunded', 'opening_cash_import_reversed') AND cash >= 0)
        OR (grp.group_kind IN ('opening_cash_imported', 'cash_credit_draw_reversed', 'opening_cash_refund_corrected') AND cash <= 0)
        OR (SELECT count(*) FROM mod_billing.platform_posting_effects x WHERE x.posting_group_id = group_id) <> (CASE WHEN ar = 0 THEN 1 ELSE 2 END)
        OR NOT EXISTS (SELECT 1 FROM mod_billing.platform_posting_effects x WHERE x.posting_group_id = group_id AND x.lane = 'available_credit' AND x.amount_delta = cash AND x.currency = grp.currency AND x.minor_units = grp.minor_units AND x.billing_account_id = grp.billing_account_id)
        OR (ar <> 0 AND NOT EXISTS (SELECT 1 FROM mod_billing.platform_posting_effects x WHERE x.posting_group_id = group_id AND x.lane = 'receivable' AND x.amount_delta = ar AND x.currency = grp.currency AND x.minor_units = grp.minor_units AND x.billing_account_id = grp.billing_account_id))
        OR EXISTS (SELECT 1 FROM mod_billing.platform_posting_effects x WHERE x.posting_group_id = group_id AND x.lane NOT IN ('receivable', 'available_credit'))
        OR EXISTS (SELECT 1 FROM mod_billing.platform_withholding_discharges x WHERE x.posting_group_id = group_id)
        OR EXISTS (SELECT 1 FROM mod_billing.platform_non_cash_credit_effects x WHERE x.posting_group_id = group_id)
        OR jsonb_array_length(expected_v4_payload->'effects') <> (CASE WHEN ar = 0 THEN 1 ELSE 2 END)
        OR EXISTS (SELECT 1 FROM jsonb_array_elements(expected_v4_payload->'effects') p WHERE NOT EXISTS (
            SELECT 1 FROM mod_billing.platform_posting_effects x WHERE x.posting_group_id = group_id
              AND x.lane = p->>'lane' AND x.amount_delta = (p->'amount_delta'->>'amount')::numeric
              AND x.currency = p->'amount_delta'->>'currency' AND x.minor_units = (p->'amount_delta'->>'minor_units')::integer))
        OR jsonb_array_length(expected_v4_payload->'opening_cash_effects') <> opening_count
        OR EXISTS (SELECT 1 FROM jsonb_array_elements(expected_v4_payload->'opening_cash_effects') p WHERE NOT EXISTS (
            SELECT 1 FROM mod_billing.platform_opening_cash_effects x WHERE x.id = (p->>'effect_id')::uuid AND x.posting_group_id = group_id AND x.evidence::jsonb = p))
        OR EXISTS (SELECT 1 FROM mod_billing.platform_opening_cash_effects x WHERE x.posting_group_id = group_id
            AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(expected_v4_payload->'opening_cash_effects') p WHERE (p->>'effect_id')::uuid = x.id))
        OR jsonb_array_length(expected_v4_payload->'settlement_allocations') <> ordinary_count
        OR EXISTS (SELECT 1 FROM jsonb_array_elements(expected_v4_payload->'settlement_allocations') p WHERE NOT EXISTS (
            SELECT 1 FROM mod_billing.platform_allocation_effects x WHERE x.id = (p->>'allocation_effect_id')::uuid AND x.posting_group_id = group_id
              AND (p->'allocation'->>'settlement_id') IS NOT DISTINCT FROM x.settlement_id::text
              AND (p->'allocation'->>'document_id') IS NOT DISTINCT FROM x.document_id::text
              AND (p->'allocation'->>'effect_kind') IS NOT DISTINCT FROM x.effect_kind
              AND (p->'allocation'->>'offsets_allocation_id') IS NOT DISTINCT FROM x.offsets_allocation_id::text
              AND (p->'allocation'->'amount_delta'->>'amount')::numeric = x.amount_delta
              AND (p->'allocation'->'amount_delta'->>'currency') = x.currency
              AND (p->'allocation'->'amount_delta'->>'minor_units')::integer = x.minor_units))
        OR EXISTS (SELECT 1 FROM mod_billing.platform_allocation_effects x WHERE x.posting_group_id = group_id
            AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(expected_v4_payload->'settlement_allocations') p WHERE (p->>'allocation_effect_id')::uuid = x.id))
      THEN RAISE EXCEPTION 'opening V4 must exactly represent every posting and concrete source effect' USING ERRCODE = 'check_violation'; END IF;
      IF jsonb_array_length(expected_v4_payload->'cash_source_order') <> ordinary_count + opening_count
        OR EXISTS (SELECT 1 FROM jsonb_array_elements(expected_v4_payload->'cash_source_order') WITH ORDINALITY p(value, ordinality)
            WHERE (p.value->>'sequence')::bigint IS DISTINCT FROM p.ordinality
              OR ((p.value->>'allocation_effect_id') IS NULL) = ((p.value->>'opening_effect_id') IS NULL)
              OR (p.value->>'allocation_effect_id' IS NOT NULL AND NOT EXISTS (
                  SELECT 1 FROM mod_billing.platform_allocation_effects x WHERE x.id = (p.value->>'allocation_effect_id')::uuid AND x.posting_group_id = group_id))
              OR (p.value->>'opening_effect_id' IS NOT NULL AND NOT EXISTS (
                  SELECT 1 FROM mod_billing.platform_opening_cash_effects x WHERE x.id = (p.value->>'opening_effect_id')::uuid AND x.posting_group_id = group_id)))
        OR EXISTS (SELECT 1 FROM jsonb_array_elements(expected_v4_payload->'cash_source_order') p
            GROUP BY p->>'allocation_effect_id', p->>'opening_effect_id' HAVING count(*) <> 1)
      THEN RAISE EXCEPTION 'V4 source ordering must bind each actual source effect once' USING ERRCODE = 'check_violation'; END IF;
      IF grp.group_kind IN ('opening_cash_imported', 'opening_cash_import_reversed') THEN
        SELECT count(*) INTO n FROM mod_billing.platform_opening_import_receipts x WHERE x.posting_group_id = group_id;
        SELECT * INTO receipt FROM mod_billing.platform_opening_import_receipts x WHERE x.posting_group_id = group_id;
        ev_receipt := receipt.evidence::jsonb;
        IF n <> 1 OR expected_v4_payload->'import_receipt' IS DISTINCT FROM ev_receipt OR ordinary_count <> 0
          OR ar <> 0 OR abs(cash) <> receipt.total_residual THEN
            RAISE EXCEPTION 'opening recognition/unwind requires its exact receipt and no new cash settlement or invoice' USING ERRCODE = 'check_violation';
        END IF;
        IF grp.group_kind = 'opening_cash_imported' THEN
          IF receipt.receipt_kind <> 'import'
            OR (SELECT coalesce(sum(x.residual_amount), 0) FROM mod_billing.platform_opening_cash_lots x WHERE x.receipt_id = receipt.id) <> receipt.total_residual
            OR (SELECT count(*) FROM mod_billing.platform_opening_cash_lots x WHERE x.receipt_id = receipt.id) <> jsonb_array_length(ev_receipt->'lot_ids')
            OR (SELECT count(*) FROM mod_billing.platform_opening_cash_lots x WHERE x.receipt_id = receipt.id) <> (SELECT count(*) FROM jsonb_array_elements(ev_receipt->'manifest'->'cash_lots') p WHERE p->'partition' = ev_receipt->'partition')
            OR EXISTS (SELECT 1 FROM mod_billing.platform_opening_cash_lots x WHERE x.receipt_id = receipt.id
                AND ((ev_receipt->'lot_ids'->>(x.sequence - 1)) IS DISTINCT FROM x.id::text
                    OR NOT EXISTS (SELECT 1 FROM mod_billing.platform_opening_cash_effects e WHERE e.lot_id = x.id AND e.posting_group_id = group_id AND e.effect_kind = 'recognition' AND e.amount_delta = x.residual_amount)))
            OR opening_count <> jsonb_array_length(ev_receipt->'lot_ids') THEN
              RAISE EXCEPTION 'opening import must represent every ordered selected lot exactly' USING ERRCODE = 'check_violation';
          END IF;
        ELSE
          IF receipt.receipt_kind <> 'unwind' OR (expected_v4_payload->>'corrects_posting_group_id') IS DISTINCT FROM (ev_receipt->'verification'->>'original_posting_group_id')
            OR EXISTS (SELECT 1 FROM mod_billing.platform_opening_cash_lots x WHERE x.receipt_id = receipt.original_receipt_id AND x.residual_amount > 0
                AND NOT EXISTS (SELECT 1 FROM mod_billing.platform_opening_cash_effects e WHERE e.lot_id = x.id AND e.posting_group_id = group_id AND e.effect_kind = 'import_unwind' AND e.amount_delta = -x.residual_amount))
            OR opening_count <> (SELECT count(*) FROM mod_billing.platform_opening_cash_lots x WHERE x.receipt_id = receipt.original_receipt_id AND x.residual_amount > 0) THEN
              RAISE EXCEPTION 'opening unwind must reverse each nonzero principal exactly' USING ERRCODE = 'check_violation';
          END IF;
        END IF;
      ELSE
        IF expected_v4_payload->>'import_receipt' IS NOT NULL
          OR EXISTS (SELECT 1 FROM mod_billing.platform_opening_import_receipts x WHERE x.posting_group_id = group_id)
          OR EXISTS (SELECT 1 FROM mod_billing.platform_opening_cash_lots x WHERE x.posting_group_id = group_id) THEN
            RAISE EXCEPTION 'opening use cannot create new principal or receipts' USING ERRCODE = 'check_violation';
        END IF;
        IF grp.group_kind = 'opening_cash_applied' AND (opening_count = 0 OR ar <> cash
            OR EXISTS (SELECT 1 FROM mod_billing.platform_opening_cash_effects x WHERE x.posting_group_id = group_id AND x.effect_kind <> 'application')
            OR EXISTS (SELECT 1 FROM mod_billing.platform_allocation_effects x WHERE x.posting_group_id = group_id AND (x.effect_kind <> 'allocation' OR x.amount_delta <= 0 OR x.offsets_allocation_id IS NOT NULL OR x.document_id IS NULL))) THEN
          RAISE EXCEPTION 'opening-bearing draw requires exact positive application sources' USING ERRCODE = 'check_violation';
        END IF;
        IF grp.group_kind = 'cash_credit_draw_reversed' THEN
          SELECT * INTO original FROM mod_billing.platform_posting_groups x WHERE x.id = (expected_v4_payload->>'corrects_posting_group_id')::uuid;
          IF original.id IS NULL OR original.group_kind <> 'opening_cash_applied' OR original.billing_account_id <> grp.billing_account_id
            OR original.currency <> grp.currency OR original.minor_units <> grp.minor_units OR ar <> cash
            OR EXISTS (SELECT 1 FROM mod_billing.platform_opening_cash_effects x WHERE x.posting_group_id = group_id
                AND (x.effect_kind <> 'application_inverse' OR NOT EXISTS (SELECT 1 FROM mod_billing.platform_opening_cash_effects e WHERE e.id = x.original_effect_id AND e.posting_group_id = original.id)))
            OR EXISTS (SELECT 1 FROM mod_billing.platform_allocation_effects x WHERE x.posting_group_id = group_id
                AND (x.effect_kind <> 'reversal' OR x.amount_delta >= 0 OR NOT EXISTS (SELECT 1 FROM mod_billing.platform_allocation_effects e WHERE e.id = x.offsets_allocation_id AND e.posting_group_id = original.id))) THEN
              RAISE EXCEPTION 'mixed draw inverse requires both-source concrete original affinity' USING ERRCODE = 'check_violation';
          END IF;
        END IF;
        IF grp.group_kind IN ('opening_cash_refunded', 'opening_cash_refund_corrected') AND (ordinary_count <> 0 OR opening_count <> 1 OR ar <> 0) THEN
          RAISE EXCEPTION 'opening refund/correction has one exact lot and no invoice allocation' USING ERRCODE = 'check_violation';
        END IF;
      END IF;
      SELECT count(*) INTO affected_count FROM (
        SELECT x.document_id FROM mod_billing.platform_opening_cash_effects x WHERE x.posting_group_id = group_id AND x.document_id IS NOT NULL
        UNION SELECT x.document_id FROM mod_billing.platform_allocation_effects x WHERE x.posting_group_id = group_id AND x.document_id IS NOT NULL
      ) documents;
      IF (SELECT count(*) FROM mod_billing.platform_receivable_exposure_facts x WHERE x.posting_group_watermark = group_id)
          + (SELECT count(*) FROM mod_billing.platform_receivable_exposure_facts_v2 x WHERE x.posting_group_id = group_id) <> affected_count THEN
        RAISE EXCEPTION 'opening posting requires one exact exposure per affected invoice' USING ERRCODE = 'check_violation';
      END IF;
      FOR invoice_id IN (
        SELECT x.document_id FROM mod_billing.platform_opening_cash_effects x WHERE x.posting_group_id = group_id AND x.document_id IS NOT NULL
        UNION SELECT x.document_id FROM mod_billing.platform_allocation_effects x WHERE x.posting_group_id = group_id AND x.document_id IS NOT NULL
      ) LOOP
        expected_room := mod_billing.opening_platform_invoice_room_at(invoice_id, grp.billing_account_id, grp.source_version);
        IF expected_room IS NULL OR expected_room < 0 OR NOT EXISTS (
          SELECT 1 FROM mod_billing.platform_receivable_exposure_facts x WHERE x.document_id = invoice_id AND x.posting_group_watermark = group_id
            AND x.billing_account_id = grp.billing_account_id AND x.source_version = grp.source_version
            AND x.currency = grp.currency AND x.minor_units = grp.minor_units
            AND x.source_authority = 'internal' AND x.projection_mode = 'authoritative'
            AND x.collectible_receivable = expected_room
          UNION ALL SELECT 1 FROM mod_billing.platform_receivable_exposure_facts_v2 x
            WHERE x.document_id = invoice_id AND x.posting_group_id = group_id
              AND x.billing_account_id = grp.billing_account_id AND x.source_version = grp.source_version
              AND x.currency = grp.currency AND x.minor_units = grp.minor_units
              AND x.collectible_receivable = expected_room
        ) THEN RAISE EXCEPTION 'opening invoice exposure must match exact resolved source room' USING ERRCODE = 'check_violation'; END IF;
      END LOOP;
      IF NOT EXISTS (SELECT 1 FROM public.platform_outbox_events x WHERE x.event_type = 'billing.accounting.fact.v4' AND x.payload::jsonb = expected_v4_payload) THEN
        RAISE EXCEPTION 'opening V4 requires its atomic outbox evidence' USING ERRCODE = 'check_violation';
      END IF;
      RETURN NEW;
    END;
    $function$"""


_QUEUE_TENANT = """
CREATE TABLE mod_billing.opening_check_queue (
    txid bigint NOT NULL,
    tenant_id uuid NOT NULL,
    kind varchar(16) NOT NULL,
    group_id uuid NOT NULL,
    CONSTRAINT pk_opening_check_queue PRIMARY KEY (txid, tenant_id, kind, group_id),
    CONSTRAINT ck_opening_check_queue_kind CHECK (kind IN ('account', 'posting')),
    CONSTRAINT fk_opening_check_queue_tenant FOREIGN KEY (tenant_id)
      REFERENCES public.tenants (id) ON DELETE CASCADE
);
ALTER TABLE mod_billing.opening_check_queue ENABLE ROW LEVEL SECURITY;
ALTER TABLE mod_billing.opening_check_queue FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON mod_billing.opening_check_queue
  USING (tenant_id = current_setting('app.current_tenant', true)::uuid)
  WITH CHECK (tenant_id = current_setting('app.current_tenant', true)::uuid);
REVOKE ALL ON mod_billing.opening_check_queue FROM PUBLIC, app_user, platform_api;
CREATE CONSTRAINT TRIGGER opening_check_queue_account_run
  AFTER INSERT ON mod_billing.opening_check_queue
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind = 'account')
  EXECUTE FUNCTION mod_billing.run_opening_account_check();
CREATE CONSTRAINT TRIGGER opening_check_queue_posting_run
  AFTER INSERT ON mod_billing.opening_check_queue
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind = 'posting')
  EXECUTE FUNCTION mod_billing.run_opening_posting_check();
"""

_QUEUE_PLATFORM = """
CREATE TABLE mod_billing.platform_opening_check_queue (
    txid bigint NOT NULL,
    kind varchar(16) NOT NULL,
    group_id uuid NOT NULL,
    CONSTRAINT pk_platform_opening_check_queue PRIMARY KEY (txid, kind, group_id),
    CONSTRAINT ck_platform_opening_check_queue_kind CHECK (kind IN ('account', 'posting'))
);
REVOKE ALL ON mod_billing.platform_opening_check_queue FROM PUBLIC, app_user, platform_api;
CREATE CONSTRAINT TRIGGER platform_opening_check_queue_account_run
  AFTER INSERT ON mod_billing.platform_opening_check_queue
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind = 'account')
  EXECUTE FUNCTION mod_billing.run_platform_opening_account_check();
CREATE CONSTRAINT TRIGGER platform_opening_check_queue_posting_run
  AFTER INSERT ON mod_billing.platform_opening_check_queue
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind = 'posting')
  EXECUTE FUNCTION mod_billing.run_platform_opening_posting_check();
"""


_IMMEDIATE_TENANT = """
DO $$
DECLARE t record;
BEGIN
  FOR t IN
    SELECT g.tgname AS trigger_name, c.relname AS table_name, p.proname AS function_name
    FROM pg_catalog.pg_trigger g
    JOIN pg_catalog.pg_class c ON c.oid = g.tgrelid
    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'mod_billing'
    JOIN pg_catalog.pg_proc p ON p.oid = g.tgfoid
    WHERE NOT g.tgisinternal AND g.tgdeferrable AND g.tginitdeferred
      AND p.proname IN ('check_opening_account', 'check_opening_posting')
      AND c.relname NOT IN ('documents', 'opening_historical_discharge_claims')
  LOOP
    EXECUTE format('DROP TRIGGER %I ON mod_billing.%I', t.trigger_name, t.table_name);
    EXECUTE format(
      'CREATE TRIGGER %I AFTER INSERT ON mod_billing.%I FOR EACH ROW EXECUTE FUNCTION mod_billing.%I()',
      t.trigger_name, t.table_name, t.function_name);
  END LOOP;
END $$;
"""

_IMMEDIATE_PLATFORM = """
DO $$
DECLARE t record;
BEGIN
  FOR t IN
    SELECT g.tgname AS trigger_name, c.relname AS table_name, p.proname AS function_name
    FROM pg_catalog.pg_trigger g
    JOIN pg_catalog.pg_class c ON c.oid = g.tgrelid
    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'mod_billing'
    JOIN pg_catalog.pg_proc p ON p.oid = g.tgfoid
    WHERE NOT g.tgisinternal AND g.tgdeferrable AND g.tginitdeferred
      AND p.proname IN ('check_platform_opening_account', 'check_platform_opening_posting')
      AND c.relname NOT IN ('platform_documents', 'platform_opening_historical_discharge_claims')
  LOOP
    EXECUTE format('DROP TRIGGER %I ON mod_billing.%I', t.trigger_name, t.table_name);
    EXECUTE format(
      'CREATE TRIGGER %I AFTER INSERT ON mod_billing.%I FOR EACH ROW EXECUTE FUNCTION mod_billing.%I()',
      t.trigger_name, t.table_name, t.function_name);
  END LOOP;
END $$;
"""


_REVOKE_TENANT = """
REVOKE EXECUTE ON FUNCTION mod_billing.check_opening_account() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION mod_billing.check_opening_posting() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION mod_billing.run_opening_account_check() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION mod_billing.run_opening_posting_check() FROM PUBLIC;
"""

_REVOKE_PLATFORM = """
REVOKE EXECUTE ON FUNCTION mod_billing.check_platform_opening_account() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION mod_billing.check_platform_opening_posting() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION mod_billing.run_platform_opening_account_check() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION mod_billing.run_platform_opening_posting_check() FROM PUBLIC;
"""


_PIN_ROOM_TENANT = """
ALTER FUNCTION mod_billing.opening_invoice_room_at(uuid, uuid, bigint, uuid)
  SET search_path = pg_catalog, pg_temp;
"""

_PIN_ROOM_PLATFORM = """
ALTER FUNCTION mod_billing.opening_platform_invoice_room_at(uuid, uuid, bigint)
  SET search_path = pg_catalog, pg_temp;
"""


def _require(bind: Connection, name: str) -> None:
    installed = bind.exec_driver_sql(
        "SELECT to_regprocedure('mod_billing." + name + "()') IS NOT NULL"
    ).scalar()
    if not installed:
        raise RuntimeError(f"mod_billing.{name}() is not installed; refusing")


def _require_signature(bind: Connection, signature: str) -> None:
    installed = bind.exec_driver_sql(
        "SELECT to_regprocedure('mod_billing." + signature + "') IS NOT NULL"
    ).scalar()
    if not installed:
        raise RuntimeError(f"mod_billing.{signature} is not installed; refusing")


def upgrade() -> None:
    bind = op.get_bind()
    planes = selected_module_planes("billing")
    if ModulePlane.TENANT in planes:
        op.execute(_RUN_OPENING_ACCOUNT)
        op.execute(_RUN_OPENING_POSTING)
        op.execute(_QUEUE_TENANT)
        op.execute(_IMMEDIATE_TENANT)
        _require(bind, "admit_opening_receipt")
        op.execute(_ADMIT_OPENING_RECEIPT)
        _require(bind, "guard_opening_window")
        op.execute(_GUARD_OPENING_WINDOW)
        _require(bind, "capture_opening_admission")
        op.execute(_CAPTURE_OPENING_ADMISSION)
        _require(bind, "admit_opening_lot")
        op.execute(_ADMIT_OPENING_LOT)
        _require(bind, "admit_receivable_basis")
        op.execute(_ADMIT_RECEIVABLE_BASIS)
        _require(bind, "check_opening_account")
        op.execute(_CHECK_OPENING_ACCOUNT)
        _require(bind, "check_opening_posting")
        op.execute(_CHECK_OPENING_POSTING)
        _require(bind, "admit_opening_late_item")
        op.execute(_ADMIT_OPENING_LATE_ITEM)
        _require_signature(
            bind,
            "opening_closure_defects(uuid,uuid,jsonb,text[],boolean)",
        )
        op.execute(_OPENING_CLOSURE_DEFECTS_TENANT)
        _require(bind, "guard_opening_hold_admission")
        op.execute(_GUARD_OPENING_HOLD_ADMISSION)
        op.execute(_REVOKE_TENANT)
        op.execute(_PIN_ROOM_TENANT)
    if ModulePlane.PLATFORM in planes:
        op.execute(_RUN_PLATFORM_OPENING_ACCOUNT)
        op.execute(_RUN_PLATFORM_OPENING_POSTING)
        op.execute(_QUEUE_PLATFORM)
        op.execute(_IMMEDIATE_PLATFORM)
        _require(bind, "admit_platform_opening_receipt")
        op.execute(_ADMIT_PLATFORM_OPENING_RECEIPT)
        _require(bind, "guard_platform_opening_window")
        op.execute(_GUARD_PLATFORM_OPENING_WINDOW)
        _require(bind, "capture_platform_opening_admission")
        op.execute(_CAPTURE_PLATFORM_OPENING_ADMISSION)
        _require(bind, "admit_platform_opening_lot")
        op.execute(_ADMIT_PLATFORM_OPENING_LOT)
        _require(bind, "admit_platform_receivable_basis")
        op.execute(_ADMIT_PLATFORM_RECEIVABLE_BASIS)
        _require(bind, "check_platform_opening_account")
        op.execute(_CHECK_PLATFORM_OPENING_ACCOUNT)
        _require(bind, "check_platform_opening_posting")
        op.execute(_CHECK_PLATFORM_OPENING_POSTING)
        _require_signature(bind, "opening_closure_defects(uuid,jsonb,text[],boolean)")
        op.execute(_OPENING_CLOSURE_DEFECTS_PLATFORM)
        _require(bind, "guard_platform_opening_hold_admission")
        op.execute(_GUARD_PLATFORM_OPENING_HOLD_ADMISSION)
        op.execute(_REVOKE_PLATFORM)
        op.execute(_PIN_ROOM_PLATFORM)


def downgrade() -> None:
    raise RuntimeError("Billing opening custody cannot be reopened by downgrade")
