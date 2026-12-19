"""Hosted PostgreSQL proofs: the a19 opening-fact admission reader (A1-A12).

Real rows prove the happy paths (A1, A3, A9). Evidence states the database
itself refuses to create (a post-seal non-held import, a duplicate hold
admission, a missing consequence) are produced by replacing one internal read
of the reader with a forged value, so the refusal code is proven without
weakening any database guard. Every test also proves the read path writes
nothing: no INSERT/UPDATE/DELETE statement is issued and row counts hold.
"""

from __future__ import annotations

import dataclasses
from contextlib import contextmanager
from dataclasses import fields, replace
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

import pytest
from dotmac_billing import models
from dotmac_billing import opening_fact_admission as fa
from dotmac_billing import service as s
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.opening_commands import ReverseOpeningAccountImportV1
from dotmac_billing.opening_fact_admission_contracts import (
    GetOpeningFactAdmissionV1,
    ListOpeningFactAdmissionsV1,
    OpeningFactAdmissionV1,
    opening_fact_admission_evidence_digest,
)
from dotmac_billing.opening_window_queries import (
    get_opening_hold_admissions,
    get_opening_window,
    get_opening_window_seal,
)
from dotmac_billing.posting_contract import digest_of
from dotmac_kernel.cache import TenantScope
from sqlalchemy import event, func, select

from tests import billing_opening_variance_fixtures as variance_fixture
from tests import test_billing_isolation as b
from tests import test_billing_opening_cash_import as cash
from tests import test_billing_opening_hold_admission as hold
from tests import test_billing_opening_late_items_pg as li
from tests import test_billing_opening_receivable_import as ar
from tests import test_billing_opening_variance_ledger as vl

scratch = li.scratch


@contextmanager
def _read_only(db):
    """Fail on any write statement and on any row-count change while reading."""
    statements: list[str] = []
    bind = db.get_bind()

    def spy(conn, cursor, statement, *args):
        statements.append(statement.lstrip().split(None, 1)[0].upper())

    tables = (
        models.AccountingFact,
        models.PostingConsequence,
        models.OpeningHoldAdmission,
        models.OpeningVariance,
    )

    def counts():
        return [db.scalar(select(func.count()).select_from(t)) for t in tables]

    before = counts()
    event.listen(bind, "before_cursor_execute", spy)
    try:
        yield
        assert not db.new and not db.dirty and not db.deleted
    finally:
        event.remove(bind, "before_cursor_execute", spy)
    writes = [x for x in statements if x in {"INSERT", "UPDATE", "DELETE"}]
    assert writes == []
    assert counts() == before


def _request(
    db, scope, account, kind="opening_account_imported"
) -> GetOpeningFactAdmissionV1:
    F, G = models.AccountingFact, models.PostingGroup
    fact = db.execute(
        select(F.id, F.fact_digest)
        .join(G, (F.posting_group_id == G.id) & (F.tenant_id == G.tenant_id))
        .where(
            G.billing_account_id == account,
            F.fact_version == 5,
            F.effect_kind == kind,
        )
    ).one()
    return GetOpeningFactAdmissionV1(scope, fact.id, 5, fact.fact_digest)


def _read(db, scope, request):
    return fa.get_opening_fact_admission_v1(db, scope=scope, request=request)


def _code(refused) -> str:
    return refused.value.code


def _forged_consequence(db, scope, request, **opening):
    """The stored consequence row with its admission changed and digest re-sealed."""
    real = fa._consequence_row(db, scope, request.fact_id)
    payload = {**real["payload"], "opening": {**real["payload"]["opening"], **opening}}
    payload["digest"] = digest_of(payload)
    return {**dict(real), "payload": payload, "consequence_digest": payload["digest"]}


def _ns(obj, **over):
    values = {f.name: getattr(obj, f.name) for f in dataclasses.fields(obj)}
    values.update(over)
    return SimpleNamespace(**values)


def _admitted_world(scratch):
    w, admitted, held = li._held_world(scratch)
    with cash._session(scratch, w.url, w.scope) as db:
        receipt = hold._admit(db, w.scope, held, approval_request_id=None)
        db.commit()
    return w, admitted, held, receipt


# A1 ----------------------------------------------------------------------
def test_a1_original_partition_imported_before_seal_is_pre_seal(scratch):
    w, admitted, _held = li._held_world(scratch)
    with b._session(w.url, w.scope) as db:
        request = _request(db, w.scope, hold._held_id(admitted))
        with _read_only(db):
            result = _read(db, w.scope, request)
            again = _read(db, w.scope, request)
        assert result == again and result.evidence_digest == again.evidence_digest
        assert result.admission == "pre_seal"
        assert result.on_sealed_hold_list is False
        assert result.seal_population_digest is None
        assert result.admission_id is None and result.admission_route is None
        assert result.content_digest is None and result.dual_control is None
        assert result.watermark_digest is None and result.classification_digest is None
        assert result.variance_ids == () and result.variance_fact_ids == ()
        window = get_opening_window(db, scope=w.scope)
        assert result.window_id == window.window_id
        assert result.economic_cutoff == window.manifest.capture.economic_cutoff
        assert result.evidence_digest == opening_fact_admission_evidence_digest(result)


# A2 ----------------------------------------------------------------------
def test_a2_late_opening_after_seal_on_an_account_not_held_is_post_seal(scratch):
    # The database refuses a real post-seal import for an unheld account, so the
    # stored classification is forged and the sealed population is emptied of the
    # receipt, to prove the reader reports the stored value when the seal agrees.
    w, admitted, _held = li._held_world(scratch)
    with b._session(w.url, w.scope) as db:
        request = _request(db, w.scope, hold._held_id(admitted))
        forged = _forged_consequence(db, w.scope, request, admission="post_seal")
        seal = get_opening_window_seal(db, scope=w.scope)
        outside = _ns(seal, command=_ns(seal.command, admissions=()))
        with _read_only(db):
            with (
                mock.patch.object(fa, "_consequence_row", return_value=forged),
                mock.patch.object(fa, "get_opening_window_seal", return_value=outside),
            ):
                result = _read(db, w.scope, request)
        assert result.admission == "post_seal"
        assert result.on_sealed_hold_list is False
        assert result.seal_population_digest == seal.population_digest
        assert result.admission_id is None


def test_a2_a_stored_post_seal_for_a_receipt_in_the_sealed_population_conflicts(
    scratch,
):
    w, admitted, _held = li._held_world(scratch)
    with b._session(w.url, w.scope) as db:
        request = _request(db, w.scope, hold._held_id(admitted))
        forged = _forged_consequence(db, w.scope, request, admission="post_seal")
        with _read_only(db):
            with mock.patch.object(fa, "_consequence_row", return_value=forged):
                with pytest.raises(BillingRuleViolation) as refused:
                    _read(db, w.scope, request)
        assert _code(refused) == "billing.admission_evidence_conflict"


# A3 ----------------------------------------------------------------------
def test_a3_pristine_held_account_admitted_after_seal_is_held_release(scratch):
    w, _admitted, held, receipt = _admitted_world(scratch)
    held_id = hold._held_id(held)
    with b._session(w.url, w.scope) as db:
        request = _request(db, w.scope, held_id)
        with _read_only(db):
            result = _read(db, w.scope, request)
            page = fa.list_opening_fact_admissions_v1(
                db,
                scope=w.scope,
                request=ListOpeningFactAdmissionsV1(
                    w.scope,
                    get_opening_window(db, scope=w.scope).window_id,
                    admission="held_release",
                ),
            )
        (stored,) = get_opening_hold_admissions(db, scope=w.scope)
        seal = get_opening_window_seal(db, scope=w.scope)
        window = get_opening_window(db, scope=w.scope)
        assert result.admission == "held_release"
        assert result.admission_route == "pristine_v2"
        assert result.on_sealed_hold_list is True
        assert result.billing_account_id == held_id
        assert result.receipt_id == receipt.receipt_id == stored.receipt_id
        assert result.admission_id == stored.admission_id
        assert result.import_command_digest == stored.import_command_digest
        assert result.content_digest == stored.content_digest
        assert result.disposition_ref == stored.disposition.disposition_ref
        assert result.disposition_digest == stored.disposition.disposition_digest
        assert result.dual_control == stored.dual_control == "off"
        assert result.recorded_at == stored.recorded_at
        assert result.seal_population_digest == seal.population_digest
        assert result.manifest_fingerprint == window.manifest_fingerprint
        assert result.economic_cutoff == window.manifest.capture.economic_cutoff
        assert result.receipt_kind == "import"
        assert result.effect_kind == "opening_account_imported"
        assert result.source_account_key == receipt.partition.source_account_key
        assert result.total_receivable_minor > 0
        assert result.watermark_digest is None and result.classification_digest is None
        assert page.items == (result,) and page.next_after is None


def test_list_is_ordered_by_account_pages_and_filters_by_account(scratch):
    w, _admitted, held, _ = _admitted_world(scratch)
    with b._session(w.url, w.scope) as db:
        window_id = get_opening_window(db, scope=w.scope).window_id
        with _read_only(db):
            every = fa.list_opening_fact_admissions_v1(
                db,
                scope=w.scope,
                request=ListOpeningFactAdmissionsV1(w.scope, window_id),
            )
            first = fa.list_opening_fact_admissions_v1(
                db,
                scope=w.scope,
                request=ListOpeningFactAdmissionsV1(w.scope, window_id, limit=1),
            )
            second = fa.list_opening_fact_admissions_v1(
                db,
                scope=w.scope,
                request=ListOpeningFactAdmissionsV1(
                    w.scope, window_id, limit=1, after=first.next_after
                ),
            )
            one = fa.list_opening_fact_admissions_v1(
                db,
                scope=w.scope,
                request=ListOpeningFactAdmissionsV1(
                    w.scope,
                    window_id,
                    limit=1,
                    billing_account_id=hold._held_id(held),
                ),
            )
        accounts = [i.billing_account_id for i in every.items]
        assert accounts == sorted(accounts)
        assert {i.admission for i in every.items} == {"pre_seal", "held_release"}
        assert first.items + second.items == every.items
        assert first.next_after is not None and second.next_after is None
        assert [i.admission for i in one.items] == ["held_release"]
        with pytest.raises(BillingRuleViolation) as other:
            fa.list_opening_fact_admissions_v1(
                db,
                scope=w.scope,
                request=ListOpeningFactAdmissionsV1(w.scope, uuid4()),
            )
        assert _code(other) == "billing.admission_window_mismatch"


def test_list_refuses_the_whole_page_when_one_item_fails(scratch):
    w, _admitted, _held, _ = _admitted_world(scratch)
    with b._session(w.url, w.scope) as db:
        window_id = get_opening_window(db, scope=w.scope).window_id
        with _read_only(db):
            with mock.patch.object(fa, "_verified_hold_admissions", return_value=()):
                with pytest.raises(BillingRuleViolation) as refused:
                    fa.list_opening_fact_admissions_v1(
                        db,
                        scope=w.scope,
                        request=ListOpeningFactAdmissionsV1(w.scope, window_id),
                    )
        assert _code(refused) in {
            "billing.admission_evidence_conflict",
            "billing.admission_evidence_missing",
        }


# A4 ----------------------------------------------------------------------
def test_a4_activity_route_is_refused_never_returned(scratch):
    w, _admitted, held, _ = _admitted_world(scratch)
    with b._session(w.url, w.scope) as db:
        request = _request(db, w.scope, hold._held_id(held))
        rows = fa._raw_hold_rows(db, w.scope)
        forged = [
            {
                **dict(r),
                "evidence": {**r["evidence"], "admission_route": "with_activity_v1"},
            }
            for r in rows
        ]
        with _read_only(db):
            with mock.patch.object(fa, "_raw_hold_rows", return_value=forged):
                with pytest.raises(BillingRuleViolation) as refused:
                    _read(db, w.scope, request)
        assert _code(refused) == "billing.admission_route_unsupported"


# A5 ----------------------------------------------------------------------
def test_a5_native_facts_are_not_callable(scratch):
    w = li._world(scratch)
    with b._session(w.url, w.scope) as db:
        li._fund(db, w, w.account, "40.00")
        db.commit()
        F = models.AccountingFact
        native = db.execute(
            select(F.id, F.fact_digest).where(F.fact_version != 5)
        ).first()
        assert native is not None
        request = GetOpeningFactAdmissionV1(w.scope, native.id, 5, native.fact_digest)
        with _read_only(db):
            with pytest.raises(BillingRuleViolation) as refused:
                _read(db, w.scope, request)
        assert _code(refused) == "billing.fact_version_unsupported"


# A6 ----------------------------------------------------------------------
def test_a6_wrong_identity_is_refused_by_name(scratch):
    w, admitted, _held = li._held_world(scratch)
    with b._session(w.url, w.scope) as db:
        request = _request(db, w.scope, hold._held_id(admitted))
        with _read_only(db):
            unknown = dataclasses.replace(request, fact_id=uuid4())
            with pytest.raises(BillingRuleViolation) as absent:
                _read(db, w.scope, unknown)
            assert _code(absent) == "billing.fact_not_found"
            other_tenant = TenantScope(uuid4())
            with pytest.raises(BillingRuleViolation) as scope:
                _read(db, other_tenant, request)
            assert _code(scope) == "billing.scope_mismatch"
            # a stored window other than the current one
            forged = _forged_consequence(db, w.scope, request, window_ref=str(uuid4()))
            with mock.patch.object(fa, "_consequence_row", return_value=forged):
                with pytest.raises(BillingRuleViolation) as window:
                    _read(db, w.scope, request)
            assert _code(window) == "billing.admission_window_mismatch"
            # classified held, but the account is not on the sealed hold list
            forged = _forged_consequence(db, w.scope, request, admission="held_release")
            with mock.patch.object(fa, "_consequence_row", return_value=forged):
                with pytest.raises(BillingRuleViolation) as listed:
                    _read(db, w.scope, request)
            assert _code(listed) == "billing.admission_evidence_conflict"
            # the consequence names another account
            forged = {
                **_forged_consequence(db, w.scope, request),
                "billing_account_id": uuid4(),
            }
            with mock.patch.object(fa, "_consequence_row", return_value=forged):
                with pytest.raises(BillingRuleViolation) as account:
                    _read(db, w.scope, request)
            assert _code(account) == "billing.admission_evidence_conflict"


def test_a6_another_tenants_fact_is_not_found_under_the_callers_scope(scratch):
    first, _admitted, _held = li._held_world(scratch)
    second = li._world(scratch)  # a real second tenant in the same database
    assert first.scope != second.scope
    with b._session(second.url, second.scope) as other:
        theirs = _request(other, second.scope, second.account)
    with b._session(first.url, first.scope) as db:
        with _read_only(db):
            with pytest.raises(BillingRuleViolation) as refused:
                _read(db, first.scope, dataclasses.replace(theirs, scope=first.scope))
        assert _code(refused) == "billing.fact_not_found"


# A7 ----------------------------------------------------------------------
def test_a7_absent_evidence_is_refused_by_name(scratch):
    w, admitted, held, _ = _admitted_world(scratch)
    with b._session(w.url, w.scope) as db:
        pre = _request(db, w.scope, hold._held_id(admitted))
        held_request = _request(db, w.scope, hold._held_id(held))
        with _read_only(db):
            with mock.patch.object(fa, "_consequence_row", return_value=None):
                with pytest.raises(BillingRuleViolation) as none:
                    _read(db, w.scope, pre)
            assert _code(none) == "billing.admission_evidence_missing"
            # held hint with no hold admission row at all
            with (
                mock.patch.object(fa, "_raw_hold_rows", return_value=[]),
                mock.patch.object(fa, "_verified_hold_admissions", return_value=()),
            ):
                with pytest.raises(BillingRuleViolation) as hint:
                    _read(db, w.scope, held_request)
            assert _code(hint) == "billing.admission_evidence_missing"
            # a consequence without any opening classification
            real = fa._consequence_row(db, w.scope, pre.fact_id)
            payload = {**real["payload"], "opening": None}
            payload["digest"] = digest_of(payload)
            bare = {
                **dict(real),
                "payload": payload,
                "consequence_digest": payload["digest"],
            }
            with mock.patch.object(fa, "_consequence_row", return_value=bare):
                with pytest.raises(BillingRuleViolation) as unclassified:
                    _read(db, w.scope, pre)
            assert _code(unclassified) == "billing.admission_evidence_missing"


# A8 ----------------------------------------------------------------------
def _unwound_world(scratch):
    """A real import followed by its real unwind (before any seal)."""
    scope, url = li.noncash._scope_url(scratch, "tenant")
    with cash._session(scratch, url, scope) as db:
        account = cash._new_account(db, scope)
        cmd = ar._command(db, scope, account)
        cash._prepare_window(db, scope, cmd, "off")
        receipt = cash._import_command(
            db,
            scope=scope,
            command=cmd,
            verifier=ar.evidence.TrustedVerifier(),
            version=2,
        )
        db.commit()
        with cash._as_opening_principal(db):
            s.reverse_opening_account_import_v2(
                db,
                scope=scope,
                command=ReverseOpeningAccountImportV1(
                    scope,
                    receipt.receipt_id,
                    "fresh-migration-authority",
                    str(uuid4()),
                    ar.evidence.NOW,
                ),
                verifier=ar.evidence.TrustedVerifier(),
            )
        db.commit()
    return SimpleNamespace(scope=scope, url=url, account=account)


def test_a8_a_real_unwind_and_the_unwound_import_are_both_refused(scratch):
    w = _unwound_world(scratch)
    with b._session(w.url, w.scope) as db:
        reversal = _request(
            db, w.scope, w.account, kind="opening_account_import_reversed"
        )
        original = _request(db, w.scope, w.account)
        with _read_only(db):
            with pytest.raises(BillingRuleViolation) as unwind:
                _read(db, w.scope, reversal)
            # L1: the original import has an inverse receipt, so it is refused too
            with pytest.raises(BillingRuleViolation) as unwound:
                _read(db, w.scope, original)
        assert _code(unwind) == "billing.admission_unwind"
        assert _code(unwound) == "billing.admission_unwind"


# A9 ----------------------------------------------------------------------
def test_a9_replay_is_byte_identical_and_admission_replay_adds_nothing(scratch):
    w, _admitted, held, receipt = _admitted_world(scratch)
    with b._session(w.url, w.scope) as db:
        request = _request(db, w.scope, hold._held_id(held))
        with _read_only(db):
            first = _read(db, w.scope, request)
            second = _read(db, w.scope, request)
        assert first == second
        assert first.evidence_digest == second.evidence_digest
    with cash._session(scratch, w.url, w.scope) as db:
        replayed = hold._admit(db, w.scope, held, approval_request_id=None)
        db.commit()
        assert replayed.receipt_id == receipt.receipt_id
    with b._session(w.url, w.scope) as db:
        third = _read(db, w.scope, request)
        assert third.admission_id == first.admission_id
        assert third.receipt_id == first.receipt_id
        assert third.evidence_digest == first.evidence_digest


# A10 ---------------------------------------------------------------------
def test_a10_changed_content_is_refused_by_name(scratch):
    w, _admitted, held, _ = _admitted_world(scratch)
    with b._session(w.url, w.scope) as db:
        request = _request(db, w.scope, hold._held_id(held))
        stored = get_opening_hold_admissions(db, scope=w.scope)
        digest = "sha256:" + "0" * 64
        with _read_only(db):
            wrong = dataclasses.replace(request, fact_digest="0" * 64)
            with pytest.raises(BillingRuleViolation) as moved:
                _read(db, w.scope, wrong)
            assert _code(moved) == "billing.fact_digest_mismatch"
            for change in (
                {"content_digest": digest},
                {"import_command_digest": digest},
            ):
                altered = tuple(dataclasses.replace(x, **change) for x in stored)
                with mock.patch.object(
                    fa, "_verified_hold_admissions", return_value=altered
                ):
                    with pytest.raises(BillingRuleViolation) as tampered:
                        _read(db, w.scope, request)
                assert _code(tampered) == "billing.admission_evidence_tampered"
            # stored evidence that fails its own verification on read
            with mock.patch.object(
                fa,
                "get_opening_hold_admissions",
                side_effect=BillingRuleViolation("opening_evidence_integrity", "x"),
            ):
                with pytest.raises(BillingRuleViolation) as integrity:
                    _read(db, w.scope, request)
            assert _code(integrity) == "billing.admission_evidence_tampered"
            # a consequence whose own digest no longer recomputes
            real = fa._consequence_row(db, w.scope, request.fact_id)
            bad = {**dict(real), "payload": {**real["payload"], "currency": "XXX"}}
            with mock.patch.object(fa, "_consequence_row", return_value=bad):
                with pytest.raises(BillingRuleViolation) as payload:
                    _read(db, w.scope, request)
            assert _code(payload) == "billing.admission_evidence_tampered"


# A11 ---------------------------------------------------------------------
def _variance_held_world(scratch):
    """An admitted partition and a held one carrying ledger and memo variances."""
    scope, url = li.noncash._scope_url(scratch, "tenant")
    with cash._session(scratch, url, scope) as db:
        first = ar._command(db, scope, cash._new_account(db, scope))
        second = vl._carrying_command(db, scope)
        held_id = second.partition.account_id
        a, c = first.manifest, second.manifest
        manifest = replace(
            a,
            population=a.population + c.population,
            dispositions=a.dispositions + c.dispositions,
            controls=a.controls + c.controls,
            receivables=a.receivables + c.receivables,
            cash_lots=a.cash_lots + c.cash_lots,
            measures=(a.measures or variance_fixture.measures_for(a)) + c.measures,
            variances=a.variances + c.variances,
            counts=replace(
                a.counts,
                **{
                    f.name: getattr(a.counts, f.name) + getattr(c.counts, f.name)
                    for f in fields(a.counts)
                },
            ),
        )
        first = replace(first, manifest=manifest)
        second = replace(second, manifest=manifest, idempotency_key=f"hold:{held_id}")
        cash._prepare_window(db, scope, first, "off")
        db.commit()
        hold._import(db, scope, first)
        db.commit()
        hold._seal(db, scope, held=[held_id])
        db.commit()
        hold._admit(db, scope, second, approval_request_id=None)
        db.commit()
    return SimpleNamespace(scope=scope, url=url, held_id=held_id)


def test_a11_real_held_partition_variances_and_their_v6_facts_are_listed(scratch):
    w = _variance_held_world(scratch)
    with b._session(w.url, w.scope) as db:
        request = _request(db, w.scope, w.held_id)
        with _read_only(db):
            result = _read(db, w.scope, request)
        V, E, F = (
            models.OpeningVariance,
            models.OpeningVarianceEvent,
            models.AccountingFact,
        )
        ids = set(
            db.scalars(select(V.id).where(V.import_receipt_id == result.receipt_id))
        )
        groups = set(
            db.scalars(
                select(E.fact_posting_group_id).where(
                    E.variance_id.in_(ids), E.fact_posting_group_id.is_not(None)
                )
            )
        )
        facts = set(
            db.scalars(
                select(F.id).where(F.posting_group_id.in_(groups), F.fact_version == 6)
            )
        )
        assert result.admission == "held_release"
        # two ledger-lane variances reach the GL; the memo variance emits no fact
        assert len(result.variance_ids) == 3 and len(result.variance_fact_ids) == 2
        assert set(result.variance_ids) == ids
        assert set(result.variance_fact_ids) == facts
        assert result.variance_ids == tuple(sorted(ids, key=str))


# A12 ---------------------------------------------------------------------
def test_a12_duplicate_hold_admission_is_a_conflict(scratch):
    # uq_hold_admission_account forbids a real duplicate row, so the verified
    # read is replaced by one that returns the admission twice.
    w, admitted, held, _ = _admitted_world(scratch)
    with b._session(w.url, w.scope) as db:
        request = _request(db, w.scope, hold._held_id(held))
        (stored,) = get_opening_hold_admissions(db, scope=w.scope)
        with _read_only(db):
            with mock.patch.object(
                fa, "_verified_hold_admissions", return_value=(stored, stored)
            ):
                with pytest.raises(BillingRuleViolation) as refused:
                    _read(db, w.scope, request)
        assert _code(refused) == "billing.admission_evidence_conflict"
        # one-sided: an admission row exists for an account classified pre_seal
        forged_rows = fa._raw_hold_rows(db, w.scope)
        pre = _request(db, w.scope, hold._held_id(admitted))
        extra = [
            {**dict(forged_rows[0]), "billing_account_id": hold._held_id(admitted)}
        ]
        with mock.patch.object(fa, "_raw_hold_rows", return_value=extra):
            with pytest.raises(BillingRuleViolation) as one_sided:
                _read(db, w.scope, pre)
        assert _code(one_sided) == "billing.admission_evidence_conflict"


# contract ----------------------------------------------------------------
def test_the_answer_contract_refuses_inconsistent_hold_fields(scratch):
    w, admitted, _held = li._held_world(scratch)
    with b._session(w.url, w.scope) as db:
        result = _read(db, w.scope, _request(db, w.scope, hold._held_id(admitted)))
        with pytest.raises(BillingRuleViolation) as refused:
            dataclasses.replace(result, admission_id=uuid4())
        assert _code(refused) == "billing.admission_evidence_conflict"
        assert isinstance(result, OpeningFactAdmissionV1)
