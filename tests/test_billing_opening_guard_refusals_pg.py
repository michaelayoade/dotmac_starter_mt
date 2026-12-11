"""bi_0023 canaries: every opening guard refusal still fires, with a live control.

bi_0023 changes only HOW the guards read large ``json`` evidence (parse once per
trigger invocation) and how the window UPDATE guard compares rows. These tests
drive the real guard functions with raw SQL as the real restricted principal (or
the real migrator) and prove, for each refusal, that

* the unmutated row is ADMITTED (a positive control, so a refusal is not just a
  broken fixture), and
* one targeted defect is REFUSED with the guard's SQLSTATE and message.

They pass on bi_0022 as well as bi_0023 (the guard semantics are unchanged); the
two catalog tests at the end pin the S1/S2 shape of the installed functions.
"""

from __future__ import annotations

# SQL identifiers are closed plane/table names or fixture-generated role names.
# ruff: noqa: S608, E501
import re
from copy import deepcopy
from uuid import uuid4

import pytest
from dotmac_billing import models
from dotmac_billing import service as s
from dotmac_kernel.planes import ModulePlane
from sqlalchemy import create_engine, insert, select, text
from sqlalchemy.exc import DBAPIError

from tests import test_billing_isolation as b
from tests import test_billing_non_cash_credit as noncash
from tests import test_billing_opening_cash_import as cash
from tests import test_billing_opening_receivable_import as ar
from tests.billing_opening_window_fixtures import (
    _principal,
    _provision,
    _restricted_session,
)

ENVELOPE = "invalid immutable opening receipt envelope"
IMPORT = "opening import requires pristine target and exact import-qualified proof"
CAPTURE = "opening window binds one complete manifest"


@pytest.fixture(scope="module")
def scratch():
    with b._scratch_database((ModulePlane.TENANT, ModulePlane.PLATFORM)) as urls:
        with cash._opening_scratch(urls) as scoped:
            yield scoped


def _set(path, value):
    def mutate(evidence, plane):
        node = evidence
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value

    return mutate


def _drop(key):
    def mutate(evidence, plane):
        del evidence[key]

    return mutate


def _scope(evidence, plane):
    evidence["scope"] = {"tenant_id": str(uuid4())} if plane == "tenant" else {"x": 1}


def _amount(evidence, plane):
    evidence["total_residual"]["amount"] = "123456.00"


CASES = {
    "receipt id": (_set(["receipt_id"], str(uuid4())), ENVELOPE),
    "kind": (_set(["receipt_kind"], "unwind"), ENVELOPE),
    "request digest": (_set(["request_digest"], "f" * 64), ENVELOPE),
    "partition account": (_set(["partition", "account_id"], str(uuid4())), ENVELOPE),
    "target watermark": (_set(["target", "posting_watermark"], "other"), ENVELOPE),
    "target currency": (_set(["target", "currency"], "USD"), ENVELOPE),
    "command digest": (_set(["verification", "command_digest"], "e" * 64), ENVELOPE),
    "authority proof": (
        _set(["verification", "migration_authority_proof_ref"], "  "),
        ENVELOPE,
    ),
    "lot ids": (_drop("lot_ids"), ENVELOPE),
    "residual": (_amount, ENVELOPE),
    "scope": (_scope, ENVELOPE),
    "operation": (
        _set(["verification", "operation"], "billing.opening.import.v1"),
        IMPORT,
    ),
    "verification fingerprint": (
        _set(["verification", "manifest_fingerprint"], "d" * 64),
        IMPORT,
    ),
    "verification partition": (
        _set(["verification", "partition", "account_id"], str(uuid4())),
        IMPORT,
    ),
    "installation": (_set(["verification", "installation_id"], "other"), IMPORT),
    "source binding proof": (
        _set(["verification", "source_binding_proof_ref"], ""),
        IMPORT,
    ),
    "cash lifecycle proof": (
        _set(["verification", "cash_lifecycle_proof_ref"], ""),
        IMPORT,
    ),
    "manifest substitution": (
        _set(["manifest", "capture", "snapshot_id"], "substituted"),
        CAPTURE,
    ),
}


def _rows(scratch, plane):
    scope, url = cash.runtime._scope_url(scratch, plane)
    with b._session(url, scope) as session:
        account = cash._new_account(session, scope)
        command = ar._command(session, scope, account)
    return scope, command


@pytest.mark.parametrize("plane", ["tenant", "platform"])
def test_receipt_guard_refuses_each_defect_and_admits_the_control(scratch, plane):
    scope, command = _rows(scratch, plane)
    models = cash._models(plane)
    with _principal(scratch, plane) as principal:
        _provision(scratch, scope, principal, command)
        with _restricted_session(scratch, scope, principal) as session:
            receipt = s.import_opening_account_v2(
                session,
                scope=scope,
                command=command,
                verifier=ar.evidence.TrustedVerifier(),
            )
            receipt_table = models["OpeningImportReceipt"].__table__
            group_table = models["PostingGroup"].__table__
            receipt_row = dict(
                session.execute(
                    select(receipt_table).where(
                        receipt_table.c.id == receipt.receipt_id
                    )
                )
                .mappings()
                .one()
            )
            group_row = dict(
                session.execute(
                    select(group_table).where(
                        group_table.c.id == receipt.posting_group_id
                    )
                )
                .mappings()
                .one()
            )
            session.rollback()

            # Positive control: the exact row is admitted by the real guards.
            session.execute(insert(group_table).values(**group_row))
            session.execute(insert(receipt_table).values(**receipt_row))
            session.rollback()

            fired = {}
            for name, (mutate, fragment) in CASES.items():
                row = dict(receipt_row)
                row["evidence"] = deepcopy(receipt_row["evidence"])
                mutate(row["evidence"], plane)
                session.execute(insert(group_table).values(**group_row))
                with pytest.raises(DBAPIError) as refused:
                    session.execute(insert(receipt_table).values(**row))
                fired[name] = (
                    refused.value.orig.sqlstate,
                    refused.value.orig.diag.message_primary,
                )
                session.rollback()
                assert fragment in fired[name][1], (name, fired[name])
                assert fired[name][0] == "23514", (name, fired[name])


def _window_row(scratch, scope, principal):
    engine = create_engine(scratch[0])
    try:
        with engine.connect() as connection:
            return dict(
                connection.execute(
                    text(
                        "SELECT * FROM mod_billing.opening_windows WHERE tenant_id = :t"
                    ),
                    {"t": scope.tenant_id},
                )
                .mappings()
                .one()
            )
    finally:
        engine.dispose()


def _window_for(row, tenant_id):
    """The provisioned window re-expressed for a fresh, window-less tenant."""
    new = dict(row)
    new["id"] = uuid4()
    new["tenant_id"] = tenant_id
    evidence = deepcopy(row["evidence"])
    scope = {"tenant_id": str(tenant_id)}
    evidence["window"]["scope"] = scope
    evidence["window"]["window_id"] = str(new["id"])
    evidence["window"]["manifest"]["scope"] = scope
    evidence["verification"]["scope"] = scope
    evidence["verification"]["window_id"] = str(new["id"])
    new["evidence"] = evidence
    return new


WINDOW_CASES = {
    "window id": lambda e: e["window"].__setitem__("window_id", str(uuid4())),
    "epoch": lambda e: e["window"].__setitem__("epoch", str(uuid4())),
    "fingerprint": lambda e: e["window"].__setitem__("manifest_fingerprint", "0" * 64),
    "dual control missing": lambda e: e["window"].__delitem__("dual_control"),
    "dual control bad": lambda e: e["window"].__setitem__("dual_control", "maybe"),
    "population not an array": lambda e: e["window"]["manifest"].__setitem__(
        "population", {}
    ),
    "controls not an array": lambda e: e["window"]["manifest"].__setitem__(
        "controls", "x"
    ),
    "manifest scope": lambda e: e["window"]["manifest"].__setitem__(
        "scope", {"tenant_id": str(uuid4())}
    ),
    "operation": lambda e: e["verification"].__setitem__("operation", "other"),
    "verification scope": lambda e: e["verification"].__setitem__(
        "scope", {"tenant_id": str(uuid4())}
    ),
    "authority ref": lambda e: e["verification"].__setitem__("authority_ref", "other"),
    "population proof": lambda e: e["verification"].__setitem__(
        "complete_population_proof_ref", ""
    ),
    "authority proof": lambda e: e["verification"].__setitem__(
        "authority_proof_ref", ""
    ),
}


def test_window_provision_guard_refuses_each_defect_and_admits_the_control(scratch):
    scope, url = noncash._scope_url(scratch, "tenant")
    with b._session(url, scope) as session:
        account = cash._new_account(session, scope)
        command = ar._command(session, scope, account)
    with _principal(scratch, "tenant") as principal:
        _provision(scratch, scope, principal, command, "off")
        row = _window_row(scratch, scope, principal)

        engine = create_engine(scratch[0])
        try:
            table = models.OpeningWindow.__table__

            def attempt(mutate):
                tenant = b._create_tenants(scratch[0], 1)[0]
                candidate = _window_for(row, tenant)
                if mutate is not None:
                    mutate(candidate["evidence"])
                with engine.connect() as connection:
                    try:
                        connection.execute(insert(table).values(**candidate))
                        return None
                    except DBAPIError as error:
                        return error.orig.sqlstate, error.orig.diag.message_primary
                    finally:
                        connection.rollback()

            assert attempt(None) is None, "positive control must be admitted"
            for name, mutate in WINDOW_CASES.items():
                refused = attempt(mutate)
                assert refused is not None, name
                assert refused[0] == "42501", (name, refused)
                assert "explicit migrator provision required" in refused[1], (
                    name,
                    refused,
                )
        finally:
            engine.dispose()


def test_window_update_guard_refuses_binding_change_but_allows_one_touch(scratch):
    scope, url = noncash._scope_url(scratch, "tenant")
    with b._session(url, scope) as session:
        account = cash._new_account(session, scope)
        command = ar._command(session, scope, account)
    with _principal(scratch, "tenant") as principal:
        _provision(scratch, scope, principal, command, "off")
        bad_updates = {
            "generation skip": "SET generation = generation + 2",
            "generation repeat": "SET generation = generation",
        }
        with _restricted_session(scratch, scope, principal) as session:
            for name, assignment in bad_updates.items():
                with pytest.raises(DBAPIError) as refused:
                    session.execute(
                        text(f"UPDATE mod_billing.opening_windows {assignment}")
                    )
                session.rollback()
                assert refused.value.orig.sqlstate == "42501", name
                assert "immutable" in refused.value.orig.diag.message_primary, name
            before = session.execute(
                text("SELECT generation FROM mod_billing.opening_windows")
            ).scalar_one()
            session.execute(
                text(
                    "UPDATE mod_billing.opening_windows SET generation = generation + 1"
                )
            )
            session.commit()
            assert (
                session.execute(
                    text("SELECT generation FROM mod_billing.opening_windows")
                ).scalar_one()
                == before + 1
            )


def test_window_update_guard_refuses_a_changed_column_even_if_granted(scratch):
    """The guard, not only the column grant, freezes every non-generation column."""
    scope, url = noncash._scope_url(scratch, "tenant")
    with b._session(url, scope) as session:
        account = cash._new_account(session, scope)
        command = ar._command(session, scope, account)
    columns = (
        "epoch, manifest_version, manifest_fingerprint, principal_name, "
        "principal_oid, provision_authority_ref, evidence, evidence_digest, created_at"
    )
    updates = {
        "epoch": f"epoch = '{uuid4()}'",
        "fingerprint": f"manifest_fingerprint = '{'1' * 64}'",
        "authority": "provision_authority_ref = 'other'",
        "digest": f"evidence_digest = '{'2' * 64}'",
        "evidence": (
            "evidence = jsonb_set(evidence::jsonb, '{window,dual_control}', "
            "'\"on\"')::json"
        ),
        "created_at": "created_at = created_at + interval '1 second'",
    }
    with _principal(scratch, "tenant") as principal:
        _provision(scratch, scope, principal, command, "off")
        admin = create_engine(scratch[0])
        with admin.begin() as connection:
            connection.execute(
                text(
                    f'GRANT UPDATE ({columns}) ON mod_billing.opening_windows TO "{principal[0]}"'
                )
            )
        try:
            with _restricted_session(scratch, scope, principal) as session:
                for name, assignment in updates.items():
                    with pytest.raises(DBAPIError) as refused:
                        session.execute(
                            text(
                                "UPDATE mod_billing.opening_windows "
                                f"SET generation = generation + 1, {assignment}"
                            )
                        )
                    session.rollback()
                    assert refused.value.orig.sqlstate == "42501", name
                    assert "immutable" in refused.value.orig.diag.message_primary, (
                        name,
                        refused.value.orig.diag.message_primary,
                    )
        finally:
            with admin.begin() as connection:
                connection.execute(
                    text(
                        f'REVOKE UPDATE ({columns}) ON mod_billing.opening_windows FROM "{principal[0]}"'
                    )
                )
            admin.dispose()


def test_window_update_guard_compares_every_column_except_generation(scratch):
    """S2 pin: the explicit comparison list cannot silently miss a future column."""
    admin = create_engine(scratch[0])
    try:
        with admin.connect() as connection:
            for table, guard in (
                ("opening_windows", "guard_opening_window"),
                ("platform_opening_windows", "guard_platform_opening_window"),
            ):
                columns = {
                    row[0]
                    for row in connection.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_schema = 'mod_billing' AND table_name = :t"
                        ),
                        {"t": table},
                    )
                }
                source = connection.execute(
                    text("SELECT pg_get_functiondef(to_regprocedure(:f))"),
                    {"f": f"mod_billing.{guard}()"},
                ).scalar_one()
                update_branch = source.split("IF TG_OP = 'UPDATE' THEN", 1)[1].split(
                    "ELSE", 1
                )[0]
                for column in columns - {"generation"}:
                    assert (
                        f"NEW.{column} IS DISTINCT FROM OLD.{column}" in update_branch
                        or (
                            column == "evidence"
                            and "NEW.evidence::text IS DISTINCT FROM OLD.evidence::text"
                            in update_branch
                        )
                    ), (table, column)
                assert "to_jsonb" not in update_branch
    finally:
        admin.dispose()


def test_installed_guards_parse_large_evidence_once(scratch):
    """S1 pin: at most one cast per large-evidence record in each fixed guard."""
    admin = create_engine(scratch[0])
    try:
        with admin.connect() as connection:
            for name, record in (
                ("admit_opening_receipt", "NEW"),
                ("admit_platform_opening_receipt", "NEW"),
                ("guard_opening_window", "NEW"),
                ("guard_platform_opening_window", "NEW"),
                ("capture_opening_admission", "NEW"),
                ("capture_platform_opening_admission", "NEW"),
                ("admit_opening_lot", "receipt"),
                ("admit_platform_opening_lot", "receipt"),
                ("admit_receivable_basis", "receipt"),
                ("admit_platform_receivable_basis", "receipt"),
                ("check_opening_account", "receipt"),
                ("check_platform_opening_account", "receipt"),
                ("check_opening_posting", "receipt"),
                ("check_platform_opening_posting", "receipt"),
                ("admit_opening_late_item", "win"),
                ("guard_opening_hold_admission", "w"),
                ("guard_platform_opening_hold_admission", "w"),
                ("opening_closure_defects", "r"),
            ):
                sources = [
                    row[0]
                    for row in connection.execute(
                        text(
                            "SELECT pg_get_functiondef(p.oid) FROM pg_proc p "
                            "JOIN pg_namespace n ON n.oid = p.pronamespace "
                            "WHERE n.nspname = 'mod_billing' AND p.proname = :n"
                        ),
                        {"n": name},
                    )
                ]
                assert sources, name  # every overload is checked
                for source in sources:
                    casts = len(re.findall(rf"\b{record}\.evidence::jsonb", source))
                    assert casts == 1, (name, record, casts)
    finally:
        admin.dispose()


def test_commit_time_check_memo_token_covers_every_table_the_checks_read(scratch):
    """The once-per-group memo skips a re-check only if no table it reads changed.

    Its token sums the transaction-local write counters of an explicit table list.
    This derives every table each check reads (directly and through the mod_billing
    functions it calls) from the installed definitions and requires them all in
    that list, so a later change to a check cannot leave the token stale.
    """
    admin = create_engine(scratch[0])
    try:
        with admin.connect() as connection:
            tables = {
                (row[0], row[1])
                for row in connection.execute(
                    text(
                        "SELECT n.nspname, c.relname FROM pg_class c "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname IN ('mod_billing', 'public') AND c.relkind IN ('r', 'p')"
                    )
                )
            }
            functions = {
                row[0]: row[1]
                for row in connection.execute(
                    text(
                        "SELECT p.proname, string_agg(pg_get_functiondef(p.oid), E'\\n') "
                        "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                        "WHERE n.nspname = 'mod_billing' GROUP BY p.proname"
                    )
                )
            }

            def read(name, seen):
                found = set()
                for schema, ident in re.findall(
                    r"\b(mod_billing|public)\.([a-z_0-9]+)", functions[name]
                ):
                    if (schema, ident) in tables:
                        found.add(f"{schema}.{ident}")
                    elif ident in functions and ident not in seen:
                        seen.add(ident)
                        found |= read(ident, seen)
                return found

            for name in (
                "check_opening_account",
                "check_opening_posting",
                "check_platform_opening_account",
                "check_platform_opening_posting",
            ):
                source = functions[name]
                listed = set(
                    re.findall(r"'((?:mod_billing|public)\.[a-z_0-9]+)'", source)
                )
                needed = read(name, {name})
                assert needed <= listed, (name, sorted(needed - listed))
                assert "pg_stat_get_xact_tuples_inserted" in source
    finally:
        admin.dispose()
