"""Opening-fact admission reader (a19): read-only, verified on read, total over V5.

Reports how a V5 opening fact was admitted, from the value STORED on its posting
consequence (never recomputed from time), bound to the receipt, window, seal,
hold admission and variances. Every check passes or the call raises a named
``BillingRuleViolation``; there is no partial answer. Nothing here writes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Any, NoReturn, TypeVar
from uuid import UUID

from dotmac_kernel.cache import Scope, TenantScope
from sqlalchemy import literal, select, tuple_
from sqlalchemy.orm import Session

from dotmac_billing._opening_values import minor_units_of
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.opening_fact_admission_contracts import (
    SUPPORTED_ROUTES,
    GetOpeningFactAdmissionV1,
    ListOpeningFactAdmissionsV1,
    OpeningFactAdmissionCursorV1,
    OpeningFactAdmissionPageV1,
    OpeningFactAdmissionV1,
    evidence_digest_of,
)
from dotmac_billing.opening_hold_contracts import (
    OpeningHoldAdmissionV1,
    opening_hold_content_digest_of,
)
from dotmac_billing.opening_queries import _scoped, _table
from dotmac_billing.opening_receivable_queries import get_accounting_fact_v5
from dotmac_billing.opening_variance import get_accounting_fact_v6
from dotmac_billing.opening_window_queries import (
    get_opening_hold_admissions,
    get_opening_window,
    get_opening_window_seal,
)
from dotmac_billing.posting_contract import (
    OpeningInfo,
    PostingContractError,
    digest_of,
)

_T = TypeVar("_T")
_INTEGRITY = {"billing.opening_evidence_integrity", "billing.accounting_fact_integrity"}


def _refuse(code: str, message: str, **details: object) -> NoReturn:
    raise BillingRuleViolation(code, message, **details)


def _verified(read: Callable[[], _T]) -> _T:
    """Run a verified-on-read call; its integrity refusal is tampered evidence."""
    try:
        return read()
    except BillingRuleViolation as exc:
        if exc.code in _INTEGRITY:
            raise BillingRuleViolation(
                "admission_evidence_tampered",
                "stored opening evidence failed verification",
                cause=exc.code,
            ) from exc
        if exc.code == "billing.not_found":
            raise BillingRuleViolation(
                "admission_evidence_missing",
                "stored opening evidence is unavailable",
                cause=exc.code,
            ) from exc
        raise


def _verified_hold_admissions(
    db: Session, scope: Scope
) -> tuple[OpeningHoldAdmissionV1, ...]:
    return _verified(lambda: get_opening_hold_admissions(db, scope=scope))


def _raw_hold_rows(db: Session, scope: Scope) -> list[Any]:
    """Unverified identity columns and evidence of every hold admission row."""
    table = _table(scope, "opening_hold_admissions")
    with db.no_autoflush:
        return list(
            db.execute(
                _scoped(
                    select(
                        table.c.billing_account_id, table.c.receipt_id, table.c.evidence
                    ),
                    scope,
                    table,
                )
            )
            .mappings()
            .all()
        )


def _consequence_row(db: Session, scope: Scope, fact_id: UUID) -> Any:
    table = _table(scope, "posting_consequences")
    with db.no_autoflush:
        return (
            db.execute(
                _scoped(
                    select(table).where(table.c.accounting_fact_id == fact_id),
                    scope,
                    table,
                )
            )
            .mappings()
            .one_or_none()
        )


def _recomputed_content_digest(scope: TenantScope, item: OpeningHoldAdmissionV1) -> str:
    """The hold content digest rebuilt from the stored admission fields."""
    return opening_hold_content_digest_of(
        scope=scope,
        window_id=item.window_id,
        import_command_digest=item.import_command_digest,
        disposition_ref=item.disposition.disposition_ref,
        disposition_digest=item.disposition.disposition_digest,
        maker_ref=item.maker_ref,
    )


@dataclass
class _Context:
    """Window, seal, hold list and hold rows, read once per call."""

    db: Session
    scope: TenantScope
    window: Any = None
    seal: Any = None
    held: frozenset[UUID] = frozenset()
    raw: list[Any] = field(default_factory=list)
    _admissions: tuple[OpeningHoldAdmissionV1, ...] | None = None

    def admissions(self) -> tuple[OpeningHoldAdmissionV1, ...]:
        if self._admissions is None:
            self._admissions = _verified_hold_admissions(self.db, self.scope)
        return self._admissions


def _context(db: Session, scope: Scope) -> _Context:
    if not isinstance(scope, TenantScope):
        _refuse("scope_mismatch", "opening fact admission is tenant plane only")
    window = _verified(lambda: get_opening_window(db, scope=scope))
    if window is None:
        _refuse(
            "admission_window_mismatch", "the scope has no provisioned opening window"
        )
    seal = _verified(lambda: get_opening_window_seal(db, scope=scope))
    held = frozenset() if seal is None else frozenset(seal.command.held_account_ids)
    return _Context(db, scope, window, seal, held, _raw_hold_rows(db, scope))


def _variances(
    ctx: _Context, receipt_id: UUID
) -> tuple[tuple[UUID, ...], tuple[UUID, ...]]:
    db, scope = ctx.db, ctx.scope
    variances = _table(scope, "opening_variances")
    events = _table(scope, "opening_variance_events")
    with db.no_autoflush:
        ids = set(
            db.execute(
                _scoped(
                    select(variances.c.id).where(
                        variances.c.import_receipt_id == receipt_id
                    ),
                    scope,
                    variances,
                )
            ).scalars()
        )
        groups = (
            set(
                db.execute(
                    _scoped(
                        select(events.c.fact_posting_group_id).where(
                            events.c.variance_id.in_(list(ids)),
                            events.c.fact_posting_group_id.is_not(None),
                        ),
                        scope,
                        events,
                    )
                ).scalars()
            )
            if ids
            else set()
        )

    def v6_fact_id(group: UUID) -> UUID:
        return get_accounting_fact_v6(db, scope=scope, posting_group_id=group).fact_id

    fact_ids = {_verified(partial(v6_fact_id, group)) for group in groups}
    key = str
    return tuple(sorted(ids, key=key)), tuple(sorted(fact_ids, key=key))


def _has_unwind(db: Session, scope: TenantScope, receipt_id: UUID) -> bool:
    table = _table(scope, "opening_import_receipts")
    with db.no_autoflush:
        return (
            db.execute(
                _scoped(
                    select(table.c.id).where(table.c.original_receipt_id == receipt_id),
                    scope,
                    table,
                )
            ).first()
            is not None
        )


def _build(ctx: _Context, fact_id: UUID, fact_digest: str) -> OpeningFactAdmissionV1:
    db, scope, window, seal = ctx.db, ctx.scope, ctx.window, ctx.seal
    # 1. the fact exists in scope, is V5, and the caller's digest matches
    facts = _table(scope, "accounting_facts")
    with db.no_autoflush:
        row = (
            db.execute(
                _scoped(
                    select(
                        facts.c.id,
                        facts.c.fact_version,
                        facts.c.posting_group_id,
                        facts.c.fact_digest,
                    ).where(facts.c.id == fact_id),
                    scope,
                    facts,
                )
            )
            .mappings()
            .one_or_none()
        )
    if row is None:
        _refuse("fact_not_found", "the accounting fact does not exist in this scope")
    if row["fact_version"] != 5:
        _refuse("fact_version_unsupported", "only V5 opening facts are in contract")
    if row["fact_digest"] != fact_digest:
        _refuse("fact_digest_mismatch", "the fact digest differs from the caller's")
    fact = _verified(
        lambda: get_accounting_fact_v5(
            db, scope=scope, posting_group_id=row["posting_group_id"]
        )
    )
    receipt = fact.import_receipt
    if fact.fact_id != fact_id:
        _refuse("admission_evidence_conflict", "the fact identity disagrees")
    # 4. unwinds are out of contract (checked first: nothing else applies to them)
    if (
        receipt.receipt_kind == "unwind"
        or fact.effect_kind == "opening_account_import_reversed"
    ):
        _refuse("admission_unwind", "an import unwind carries no admission evidence")
    if (
        receipt.receipt_kind != "import"
        or fact.effect_kind != "opening_account_imported"
    ):
        _refuse("admission_evidence_conflict", "receipt and fact kind disagree")
    account = fact.billing_account_id
    if _has_unwind(db, scope, receipt.receipt_id):
        _refuse("admission_unwind", "the import has been unwound")
    # 7. lane effects equal the receipt totals
    lanes = {x.lane: minor_units_of(x.amount_delta) for x in fact.effects}
    if (
        len(fact.effects) != 2
        or lanes.get("receivable") != minor_units_of(receipt.total_receivable)
        or lanes.get("available_credit") != minor_units_of(receipt.total_residual)
        or receipt.billing_account_id != account
    ):
        _refuse(
            "admission_evidence_conflict", "lane effects differ from the receipt totals"
        )
    # 2. stored consequence, and its window
    cons = _consequence_row(db, scope, fact_id)
    if cons is None:
        _refuse("admission_evidence_missing", "no stored consequence for the fact")
    payload = cons["payload"]
    if not isinstance(payload, dict) or payload.get("digest") != digest_of(payload):
        _refuse("admission_evidence_tampered", "stored consequence digest disagrees")
    source = payload.get("source")
    if not isinstance(source, dict):
        _refuse("admission_evidence_tampered", "stored consequence source is invalid")
    if (
        cons["consequence_digest"] != payload["digest"]
        or cons["posting_group_id"] != fact.posting_group_id
        or cons["billing_account_id"] != account
        or payload.get("partition_key") != str(account)
        or source.get("document_id") != str(fact_id)
        or source.get("version") != "5"
        or source.get("fingerprint") != fact_digest
    ):
        _refuse("admission_evidence_conflict", "consequence and fact disagree")
    stored = payload.get("opening")
    if not isinstance(stored, dict):
        _refuse("admission_evidence_missing", "the consequence carries no admission")
    window_ref, stored_admission = stored.get("window_ref"), stored.get("admission")
    if not isinstance(window_ref, str) or not isinstance(stored_admission, str):
        _refuse("admission_evidence_tampered", "stored admission is invalid")
    try:
        info = OpeningInfo(window_ref, stored_admission)
    except PostingContractError:
        _refuse("admission_evidence_tampered", "stored admission is invalid")
    if (
        info.window_ref != str(window.window_id)
        or receipt.manifest_fingerprint != window.manifest_fingerprint
        or (seal is not None and seal.command.window_id != window.window_id)
    ):
        _refuse("admission_window_mismatch", "the fact belongs to another window")
    admission = info.admission
    on_list = account in ctx.held
    if seal is not None:
        # the signed seal-time population is the oracle for pre_seal
        in_population = any(
            item.receipt_id == receipt.receipt_id for item in seal.command.admissions
        )
        if (admission == "pre_seal") != in_population:
            _refuse(
                "admission_evidence_conflict",
                "the stored admission disagrees with the sealed population",
            )
    # 3. held membership, hold admission rows
    related = [
        r
        for r in ctx.raw
        if r["billing_account_id"] == account or r["receipt_id"] == receipt.receipt_id
    ]
    # 6. the route is stored with the admission; refuse any this version lacks
    for r in related:
        evidence = r["evidence"]
        route = evidence.get("admission_route") if isinstance(evidence, dict) else None
        if route is not None and route not in SUPPORTED_ROUTES:
            _refuse(
                "admission_route_unsupported",
                "this admission route is not supported by this version",
                route=str(route),
            )
    if admission == "held_release":
        if seal is None or not on_list:
            _refuse(
                "admission_evidence_conflict", "held release but account is not held"
            )
        matches = [
            m
            for m in ctx.admissions()
            if m.billing_account_id == account or m.receipt_id == receipt.receipt_id
        ]
        if not matches and not related:
            _refuse(
                "admission_evidence_missing",
                "a held release has no hold admission row",
            )
        if (
            len(matches) != 1
            or len(related) != 1
            or matches[0].billing_account_id != account
            or matches[0].receipt_id != receipt.receipt_id
            or matches[0].window_id != window.window_id
        ):
            _refuse(
                "admission_evidence_conflict",
                "held release needs exactly one matching hold admission",
            )
        hold = matches[0]
        # 5. recompute the digests the admission was stored with
        if (
            hold.import_command_digest != receipt.request_digest
            or hold.content_digest != _recomputed_content_digest(scope, hold)
            or (
                hold.dual_control == "on"
                and (
                    hold.approval is None
                    or hold.approval.content_digest != hold.content_digest
                )
            )
        ):
            _refuse(
                "admission_evidence_tampered", "hold admission digests do not recompute"
            )
    else:
        hold = None
        if related or on_list or (admission == "post_seal" and seal is None):
            _refuse(
                "admission_evidence_conflict",
                "admission classification disagrees with the hold evidence",
            )
    variance_ids, variance_fact_ids = _variances(ctx, receipt.receipt_id)
    values: dict[str, Any] = {
        "scope": scope,
        "fact_id": fact_id,
        "fact_version": 5,
        "fact_digest": fact_digest,
        "effect_kind": fact.effect_kind,
        "posting_group_id": fact.posting_group_id,
        "committed_at": fact.committed_at,
        "billing_account_id": account,
        "window_id": window.window_id,
        "manifest_fingerprint": window.manifest_fingerprint,
        "seal_population_digest": None
        if admission == "pre_seal"
        else seal.population_digest,
        "admission": admission,
        "on_sealed_hold_list": on_list,
        "receipt_id": receipt.receipt_id,
        "receipt_kind": receipt.receipt_kind,
        "request_identity": receipt.request_identity,
        "request_digest": receipt.request_digest,
        "currency": receipt.partition.currency,
        "total_residual_minor": minor_units_of(receipt.total_residual),
        "total_receivable_minor": minor_units_of(receipt.total_receivable),
        "admission_id": None if hold is None else hold.admission_id,
        "admission_route": None if hold is None else "pristine_v2",
        "import_command_digest": None if hold is None else hold.import_command_digest,
        "content_digest": None if hold is None else hold.content_digest,
        "disposition_ref": None if hold is None else hold.disposition.disposition_ref,
        "disposition_digest": None
        if hold is None
        else hold.disposition.disposition_digest,
        "dual_control": None if hold is None else hold.dual_control,
        "recorded_at": None if hold is None else hold.recorded_at,
        "watermark_digest": None,
        "classification_digest": None,
        "variance_ids": variance_ids,
        "variance_fact_ids": variance_fact_ids,
        "occurred_at": fact.occurred_at,
        "economic_cutoff": window.manifest.capture.economic_cutoff,
        "source_account_key": receipt.partition.source_account_key,
    }
    return OpeningFactAdmissionV1(**values, evidence_digest=evidence_digest_of(values))


def get_opening_fact_admission_v1(
    db: Session, *, scope: Scope, request: GetOpeningFactAdmissionV1
) -> OpeningFactAdmissionV1:
    """The verified admission of one V5 opening fact; read-only, all-or-nothing."""
    if type(request) is not GetOpeningFactAdmissionV1:
        _refuse("admission_request_invalid", "expected GetOpeningFactAdmissionV1")
    if request.scope != scope:
        _refuse("scope_mismatch", "the request scope must equal the routed scope")
    if request.fact_version != 5:
        _refuse("fact_version_unsupported", "only V5 opening facts are in contract")
    ctx = _context(db, scope)
    return _build(ctx, request.fact_id, request.fact_digest)


def list_opening_fact_admissions_v1(
    db: Session, *, scope: Scope, request: ListOpeningFactAdmissionsV1
) -> OpeningFactAdmissionPageV1:
    """Verified admissions of the window ordered by account id; any failing item
    refuses the whole page."""
    if type(request) is not ListOpeningFactAdmissionsV1:
        _refuse("admission_request_invalid", "expected ListOpeningFactAdmissionsV1")
    if request.scope != scope:
        _refuse("scope_mismatch", "the request scope must equal the routed scope")
    ctx = _context(db, scope)
    if request.window_id != ctx.window.window_id:
        _refuse("admission_window_mismatch", "the request names another window")
    facts = _table(scope, "accounting_facts")
    groups = _table(scope, "posting_groups")
    join = (facts.c.posting_group_id == groups.c.id) & (
        facts.c.tenant_id == groups.c.tenant_id
    )
    statement = (
        select(facts.c.id, facts.c.fact_digest, groups.c.billing_account_id)
        .select_from(facts.join(groups, join))
        .where(
            facts.c.fact_version == 5,
            facts.c.effect_kind == "opening_account_imported",
        )
    )
    if request.billing_account_id is not None:
        statement = statement.where(
            groups.c.billing_account_id == request.billing_account_id
        )
    if request.admission == "held_release":
        statement = statement.where(groups.c.billing_account_id.in_(list(ctx.held)))
    if request.after is not None:
        statement = statement.where(
            tuple_(groups.c.billing_account_id, facts.c.id)
            > tuple_(
                literal(
                    request.after.billing_account_id, groups.c.billing_account_id.type
                ),
                literal(request.after.fact_id, facts.c.id.type),
            )
        )
    statement = _scoped(
        statement.order_by(groups.c.billing_account_id, facts.c.id).limit(
            request.limit + 1
        ),
        scope,
        facts,
    )
    with db.no_autoflush:
        rows = db.execute(statement).mappings().all()
    page = rows[: request.limit]
    items = tuple(_build(ctx, r["id"], r["fact_digest"]) for r in page)
    if request.admission == "held_release" and any(
        i.admission != "held_release" for i in items
    ):
        _refuse("admission_evidence_conflict", "a held account has a non-held fact")
    more = len(rows) > request.limit
    last = page[-1] if page else None
    cursor = (
        OpeningFactAdmissionCursorV1(last["billing_account_id"], last["id"])
        if more and last is not None
        else None
    )
    return OpeningFactAdmissionPageV1(items, cursor)


__all__ = ["get_opening_fact_admission_v1", "list_opening_fact_admissions_v1"]
