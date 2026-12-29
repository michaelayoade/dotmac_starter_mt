"""F1 Settle: turn one confirmed payment into accepted cash and its application.

Every command runs in the caller's transaction. Nothing here commits, rolls back,
opens a savepoint, reads a clock, or holds an amount. The money facts stay with
Billing and Payments; the instance row carries references and a state only.

Application rule (no partial payments): all confirmed cash lands as available
credit. The balance then pays WHOLE invoices only, through Billing's
``apply_available_credit``; a document that does not fit is left untouched.

* The balance is the whole pooled available credit of the account, not only
  this payment's cash: it includes credit held by earlier ``unapplied``
  instances, opening lots and credit-note excess. F1 may spend all of it.
* The fit test relies on Billing refusing atomically inside its idempotency
  savepoint: a refused draw leaves no posting group and no idempotency record,
  so flows needs no savepoint of its own.
* Bound payment: accepted deductions first, then the bound invoice is paid in
  full if the balance covers what remains, else nothing is applied. The
  instance is ``settled`` either way (cash accepted, remainder as balance);
  ``unapplied`` is only for a bound document that is not collectible.
* Invoice issue (GAP-3, ``apply_balance_on_invoice_issued``): the same pass runs
  when Billing issues a postpaid invoice, so the balance pays it (and any older
  open invoice first). Quiet no-ops return an outcome; failures raise.
* Excess after a paid bound invoice, and every deposit: other open documents,
  oldest due first, whole only, skipping any that does not fit. Gated by the
  ``deposit_application`` policy. No contract-type branching here: prepaid
  customers have no open receivables, so the cash simply stays as balance.

Assembly contract for ``settle_confirmation``:

* The caller owns the transaction and calls this synchronously inside the
  confirmation transaction.
* An existing instance for the confirmation is a replay: its outcome is returned
  and no owner is called.
* Refusals decided before any owner write are persisted as a ``refused`` row and
  returned, so the caller may commit.
* An owner exception (held account, owner rule) propagates untouched. The caller
  rolls back, then calls ``record_settle_refusal`` in a NEW transaction.
* A concurrent duplicate that loses the race violates
  ``uq_settle_instances_confirmation``. That is a REPLAY, not an owner refusal:
  roll back and treat it as the replay of the winner (see
  ``is_settle_replay_conflict``). The owner postings are idempotent on their
  deterministic source references, so the loser leaves no effect.

Assembly order and permissions:

* Commit the Payments confirmation first. Both ``settle_confirmation`` and
  ``record_settle_refusal`` read it, and the latter runs in a new transaction
  that cannot see an uncommitted confirmation.
* Withholding supplied with a source other than MANUAL is refused before any
  write and the instance stays ``refused``; the person fixes the evidence (or
  the source) and retries.
* ``SettleConfirmationV2`` carries several deductions (C2b). Each is accepted
  through Billing's withholding-discharge command, in order, before the
  whole-invoice pass, so cash plus every accepted deduction decide whether an
  invoice fits. The same component or retry key twice is refused before any
  write (``duplicate_deduction_component``); the rule that deductions come only
  from a MANUAL confirmation is unchanged.
* ``retry_settle`` is a human-triggered command. The assembly must gate it with
  a permission at least as strong as the manual-cash and withholding
  permissions, and pass the actor as ``actor_ref``.
* Billing and Payments state the money: native invoices emit
  ``billing.receivable.exposure.v1`` (v2 is for imported items), and the
  instance row and flows events carry references only.
* The posting instant is the Payments cash observation's ``observed_at``: cash
  is posted on the date it was received, never a date the caller picks.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from dotmac_billing import (
    AcceptSettlementV2,
    AcceptWithholdingDischarge,
    ApplyAvailableCreditCommand,
    ApplyNonCashCredit,
    BillingPorts,
    BillingRuleViolation,
    GetFundingAvailabilityV1,
    OpenReceivableDocumentV1,
    SettlementFundingLane,
    first_default_terms_from,
    get_document_exposure,
    get_effective_account_terms,
    get_funding_availability,
    get_withholding_discharge_record,
    get_withholding_release,
    invoices_kept_from_customer,
    list_open_receivable_documents,
    loose_goodwill,
    noted_bank,
    settlement_recorded_at,
    still_to_pay,
    withholding_waiting,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from dotmac_kernel.messaging import enqueue_event
from dotmac_kernel.money import Money, currency
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_payments import (
    ConfirmationSource,
    GetConfirmedCashV1,
    GetPaymentIntentV1,
    Purpose,
    accepted_slip_v1,
    get_confirmed_cash_v1,
    get_payment_intent_v1,
    paid_by_another,
    purpose_rule,
)
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_money_flows._billing_road import actor_of, run_billing
from dotmac_money_flows._credit_dating import newest_credit_at
from dotmac_money_flows._order_hold import hold_for_order
from dotmac_money_flows.chosen import is_chosen
from dotmac_money_flows.contracts import (
    SETTLE_DEFINITION_VERSION,
    WITHHOLDING_SOURCE,
    BalanceAppliedOutcomeV1,
    BalancePassFailed,
    DepositApplication,
    InvoiceIssuedV1,
    SettleAttentionCursorV1,
    SettleConfirmationV1,
    SettleConfirmationV2,
    SettleInstanceV1,
    SettlementTargetV1,
    SettleOutcomeV1,
    SettlePolicyV1,
    SettlePorts,
    SettleRefused,
    SettleState,
    WithholdingAcceptedV1,
    WithholdingReleasedV1,
    confirmation_deductions,
    settle_transition_allowed,
)
from dotmac_money_flows.events import (
    SETTLE_ATTENTION_EVENT_TYPE,
    SETTLE_SETTLED_EVENT_TYPE,
)
from dotmac_money_flows.models import SettleInstance
from dotmac_money_flows.order_funds import EXCESS, pass_on
from dotmac_money_flows.order_port import (
    ORDER_TARGET,
    TellOrderArgs,
    order_owed,
    queue_telling,
)
from dotmac_money_flows.period_port import (
    NEXT_TARGET,
    free_to_hold,
    hold_next_period,
    period_owner,
)

_log = logging.getLogger(__name__)

CONFIRMATION_UNIQUE_CONSTRAINT = "uq_settle_instances_confirmation"
#: Constraint names a duplicate attempt can trip, as ``mf_0001`` creates them.
REPLAY_CONSTRAINTS = frozenset(
    {
        CONFIRMATION_UNIQUE_CONSTRAINT,
        "settle_instances_pkey",
        "uq_settle_instances_tenant_id_id",
    }
)

_PAGE_LIMIT = 100
_INSTANCE_NAMESPACE = uuid5(NAMESPACE_URL, "urn:dotmac:money-flows:settle:v1")

#: Billing's confirmation-evidence label for each Payments confirmation source.
_EVIDENCE = {
    "PROVIDER_CALLBACK": "provider_settled",
    "PROVIDER_RECONCILIATION": "provider_settled",
    "TRANSFER_PROOF": "uploaded_proof",
    "MANUAL": "manual_confirmed",
}
#: Billing refusals that mean "this document does not fit the balance": not
#: enough cash-backed credit, or frozen expected withholding still undischarged.
_SHORT_BALANCE = "billing.credit_insufficient_backing"
_DOES_NOT_FIT = frozenset(
    {
        _SHORT_BALANCE,
        "billing.credit_exceeds_non_withholding_room",
        # money held for a paid charge is nobody else's
        "billing.money_held",
    }
)
_POSTPAID = "postpaid"
_CASH_ACCEPTED = frozenset({"settlement_accepted"})
_CODE_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_.-")


def _tenant(scope: TenantScope) -> UUID:
    if not isinstance(scope, TenantScope):
        raise TypeError("money flows requires a TenantScope")
    return scope.tenant_id


def instance_id_for(scope: TenantScope, confirmation_id: UUID) -> UUID:
    """The deterministic instance id of a confirmation.

    Deterministic so that a duplicate attempt derives the same owner source
    references and Billing's own idempotency makes it a no-op.
    """
    return uuid5(_INSTANCE_NAMESPACE, f"{_tenant(scope)}:{confirmation_id}")


def is_settle_replay_conflict(error: BaseException) -> bool:
    """True if ``error`` is the duplicate-confirmation violation (a replay).

    A duplicate attempt derives the same deterministic instance id, so the
    database may report the primary key (or the tenant-and-id unique) before the
    confirmation constraint. All three mean the same thing. Matches the
    constraint name the driver reports and nothing else.
    """
    if not isinstance(error, IntegrityError):
        return False
    diag = getattr(error.orig, "diag", None)
    return getattr(diag, "constraint_name", None) in REPLAY_CONSTRAINTS


def order_open_documents(
    documents: list[OpenReceivableDocumentV1],
) -> list[OpenReceivableDocumentV1]:
    """Oldest due first; documents without a verified due date come last.

    Ties break on ``issued_at`` then ``document_id``.
    """

    def key(document: OpenReceivableDocumentV1) -> tuple[Any, ...]:
        verified = (
            document.due_at is not None and document.due_at_basis.value == "verified"
        )
        if verified:
            return (0, document.due_at, document.issued_at, document.document_id)
        return (1, document.issued_at, document.document_id)

    return sorted(documents, key=key)


# --------------------------------------------------------------------------
# Internal decision records
# --------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class _Refusal:
    code: str
    intent_id: UUID
    policy_version: str


@dataclass(frozen=True, slots=True)
class _Plan:
    cash: Any
    intent: Any
    policy: SettlePolicyV1
    target: SettlementTargetV1
    deposit: bool
    #: what this purpose does with the money, from ``payments.purposes``
    settle: Callable[..., Any]


@dataclass(frozen=True, slots=True)
class _Result:
    state: SettleState
    reason_code: str | None
    settlement_id: UUID
    discharge_refs: tuple[str, ...]
    applied: tuple[UUID, ...]


def _check_code(code: str) -> str:
    if not code or len(code) > 80 or any(c not in _CODE_CHARACTERS for c in code):
        raise ValueError("refusal code must be a short machine code")
    return code


def _find(
    db: Session, tenant_id: UUID, *, confirmation_id: UUID, lock: bool = False
) -> SettleInstance | None:
    statement = select(SettleInstance).where(
        SettleInstance.tenant_id == tenant_id,
        SettleInstance.confirmation_id == confirmation_id,
    )
    if lock:
        statement = statement.with_for_update()
    return db.execute(
        statement.execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _outcome(
    row: SettleInstance, *, replayed: bool, applied: tuple[UUID, ...] = ()
) -> SettleOutcomeV1:
    return SettleOutcomeV1(
        instance_id=row.id,
        state=SettleState(row.state),
        reason_code=row.reason_code,
        version=row.version,
        settlement_id=row.settlement_id,
        billing_account_id=row.billing_account_id,
        replayed=replayed,
        applied_document_ids=applied,
    )


def _view(row: SettleInstance) -> SettleInstanceV1:
    return SettleInstanceV1(
        id=row.id,
        confirmation_id=row.confirmation_id,
        intent_id=row.intent_id,
        state=SettleState(row.state),
        reason_code=row.reason_code,
        policy_version=row.policy_version,
        definition_version=row.definition_version,
        version=row.version,
        billing_account_id=row.billing_account_id,
        settlement_id=row.settlement_id,
        withholding_discharge_ref=row.withholding_discharge_ref,
        withholding_discharge_refs=_stored_refs(row),
        actor_ref=row.actor_ref,
        resolution_ref=row.resolution_ref,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _stored_refs(row: SettleInstance) -> tuple[str, ...]:
    """Every stored discharge reference; a pre-list row has only the legacy one."""
    if row.withholding_discharge_list_ref:
        return tuple(str(ref) for ref in row.withholding_discharge_list_ref)
    if row.withholding_discharge_ref:
        return (row.withholding_discharge_ref,)
    return ()


def _text(value: UUID | None) -> str | None:
    return None if value is None else str(value)


def _emit(db: Session, row: SettleInstance) -> None:
    """Outbox event in the caller's transaction; references only."""
    if SettleState(row.state) is SettleState.SETTLED:
        event_type = SETTLE_SETTLED_EVENT_TYPE
    else:
        event_type = SETTLE_ATTENTION_EVENT_TYPE
    payload: dict[str, object] = {
        "instance_id": str(row.id),
        "confirmation_id": str(row.confirmation_id),
        "intent_id": str(row.intent_id),
        "state": row.state,
        "reason_code": row.reason_code,
        "version": row.version,
        "billing_account_id": _text(row.billing_account_id),
        "settlement_id": _text(row.settlement_id),
    }
    enqueue_event(
        db,
        tenant_id=row.tenant_id,
        event_type=event_type,
        payload=payload,
        correlation_id=f"settle:{row.id}:{row.version}",
    )


def _duplicate_deduction(deductions: tuple[Any, ...]) -> bool:
    """True if two deductions name the same frozen component or retry key.

    Billing cannot discharge one component twice under two keys, and one key
    names one discharge, so either repeat is a caller error caught before any
    write.
    """
    components = [getattr(d.tax_evidence, "component_ref", None) for d in deductions]
    keys = [d.idempotency_key for d in deductions]
    return len(set(components)) != len(components) or len(set(keys)) != len(keys)


# --------------------------------------------------------------------------
# Phase 1: decisions that need no owner write
# --------------------------------------------------------------------------
def _prepare(
    db: Session,
    scope: TenantScope,
    command: SettleConfirmationV1,
    ports: SettlePorts,
) -> _Plan | _Refusal:
    cash = get_confirmed_cash_v1(
        db, scope=scope, query=GetConfirmedCashV1(command.confirmation_id)
    )
    policy = ports.policy.read(db, scope=scope)

    def refuse(code: str) -> _Refusal:
        return _Refusal(code, cash.intent_id, policy.version)

    intent = get_payment_intent_v1(
        db, scope=scope, query=GetPaymentIntentV1(command.intent_reference)
    )
    if intent is None:
        return refuse("intent_not_found")
    if intent.intent_id != cash.intent_id:
        return refuse("intent_mismatch")
    if intent.requested.currency != cash.confirmed.currency:
        return refuse("currency_mismatch")
    source = cash.source.value
    if source not in policy.accepted_confirmation_sources or source not in _EVIDENCE:
        return refuse("source_not_accepted")
    if (
        isinstance(command, SettleConfirmationV2)
        and command.withholding is not None
        and command.deductions
    ):
        return refuse("withholding_and_deductions_both_set")
    deductions = confirmation_deductions(command)
    if deductions and source != WITHHOLDING_SOURCE:
        return refuse("withholding_requires_manual_source")
    if len(deductions) > 1 and _duplicate_deduction(deductions):
        return refuse("duplicate_deduction_component")
    purpose = str(intent.purpose)
    rule = purpose_rule(purpose)
    if rule is None or rule.settle is None:
        return refuse("purpose_not_settled_here")
    # asked again now that the money is there
    if rule.check is not None and rule.check(db, scope, cash.confirmed):
        return refuse("purpose_refused")
    # The target comes only from the intent's own reference and purpose.
    target = ports.targets.resolve(
        db,
        scope=scope,
        target_reference=intent.target_reference,
        purpose=purpose,
    )
    if target is None:
        return refuse("target_unresolved")
    if rule.needs_document is True and target.bound_document_id is None:
        return refuse("bound_document_required")
    if rule.needs_document is False and target.bound_document_id is not None:
        return refuse("deposit_must_not_bind_document")
    if (
        isinstance(command, SettleConfirmationV2)
        and target.bound_document_id is not None
        and any(
            d.tax_evidence.document_id != target.bound_document_id for d in deductions
        )
    ):
        return refuse("deduction_document_not_bound")
    if target.bound_document_id is not None:
        try:
            exposure = get_document_exposure(
                db, scope=scope, document_id=target.bound_document_id
            )
        except BillingRuleViolation:
            exposure = None  # decided after the cash is accepted
        if exposure is not None and (
            exposure.billing_account_id != target.billing_account_id
        ):
            return refuse("document_account_mismatch")
    return _Plan(
        cash=cash,
        intent=intent,
        policy=policy,
        target=target,
        deposit=rule.needs_document is False,
        settle=rule.settle,
    )


# --------------------------------------------------------------------------
# Phase 2: owner writes (caller's transaction)
# --------------------------------------------------------------------------
def _less_kept_back(
    db: Session, scope: TenantScope, document: OpenReceivableDocumentV1
) -> OpenReceivableDocumentV1:
    """``document`` with what money can be put on it: the tax the customer is
    expected to keep back waits for their certificate."""
    waits = withholding_waiting(db, scope=scope, document_id=document.document_id)
    if not waits:
        return document
    owing = document.collectible_receivable
    left = Money.of(max(owing.amount - waits, Decimal(0)), owing.currency)
    return replace(document, collectible_receivable=left)


def _with_kept_back(
    db: Session, scope: TenantScope, document_id: UUID, asked: Money
) -> Money:
    """All that is open: what is asked and the tax they were to keep back."""
    waits = withholding_waiting(db, scope=scope, document_id=document_id)
    return Money.of(asked.amount + waits, asked.currency)


def _walk_open_documents(
    db: Session, scope: TenantScope, account_id: UUID, currency: Any
) -> list[OpenReceivableDocumentV1] | None:
    """Every open document of the account, all pages; None if unreadable."""
    found: list[OpenReceivableDocumentV1] = []
    cursor = None
    seen: list[object] = []
    try:
        while True:
            page = list_open_receivable_documents(
                db,
                scope=scope,
                account=account_id,
                currency=currency,
                cursor=cursor,
                limit=_PAGE_LIMIT,
            )
            found.extend(_less_kept_back(db, scope, entry) for entry in page.entries)
            cursor = page.next_cursor
            if cursor is None:
                return found
            if cursor in seen:
                return None
            seen.append(cursor)
    except BillingRuleViolation:
        return None


def has_unpaid_invoices(
    db: Session,
    tenant_id: UUID,
    billing_account_id: UUID,
    code: str,
    *,
    overdue_only: bool = False,
) -> bool:
    """Whether an invoice of the account in that currency is still to be paid,
    or past its day. Invoices that can't be read count as yes, and one with no
    known due day as past it."""
    found = _walk_open_documents(
        db, TenantScope(tenant_id), billing_account_id, currency(code)
    )
    if found is None or not overdue_only:
        return found is None or bool(found)
    today = company_day(db, tenant_id, datetime.now(UTC))
    return any(
        one.due_at is None or company_day(db, tenant_id, one.due_at) < today
        for one in found
    )


def _shown(
    db: Session,
    scope: TenantScope,
    account_id: UUID,
    documents: list[OpenReceivableDocumentV1],
) -> list[OpenReceivableDocumentV1]:
    """Money and goodwill go by themselves only to invoices the account's
    customer sees; one from before a gift takes money by a person's choice."""
    kept = invoices_kept_from_customer(db, scope.tenant_id, account_id)
    return [d for d in documents if d.document_id not in kept]


def _pay_in_order(
    documents: list[OpenReceivableDocumentV1],
    pay_whole: Callable[[OpenReceivableDocumentV1], str | None],
    *,
    skip: UUID | None = None,
) -> None:
    """The one whole-only pass shared by deposits and invoice issue (GAP-3).

    Oldest due first, whole only, skipping any that does not fit. A refusal for
    lack of balance (the balance only shrinks here) bounds every amount at or
    above it, so those are skipped without another owner call. A
    withholding-room refusal is per document: no bound.
    """
    ceiling: Money | None = None
    for document in order_open_documents(documents):
        if document.document_id == skip:
            continue
        outstanding = document.collectible_receivable
        if not outstanding.is_positive:
            continue
        if ceiling is not None and outstanding >= ceiling:
            continue
        code = pay_whole(document)
        if code == _SHORT_BALANCE and (ceiling is None or outstanding < ceiling):
            ceiling = outstanding


def _accept_deduction(
    db: Session,
    scope: TenantScope,
    wht: Any,
    account_id: UUID,
    cash: Any,
    settlement_id: UUID,
    key: str,
) -> UUID:
    return run_billing(
        db,
        scope,
        "billing.tax.record",
        AcceptWithholdingDischarge(
            scope=scope,
            billing_account_id=account_id,
            document_id=wht.tax_evidence.document_id,
            idempotency_key=wht.idempotency_key,
            source_owner=wht.source_owner,
            source_ref=wht.source_ref,
            claim_ref=wht.claim_ref,
            claimed_amount=wht.claimed,
            accepted_amount=wht.accepted,
            tax_evidence=wht.tax_evidence,
            authorization_actor_ref=wht.authorization_actor_ref,
            authorization_evidence_ref=wht.authorization_evidence_ref,
            occurred_at=cash.observed_at,
            certificate_observation=wht.certificate_observation,
            settlement_id=settlement_id,
        ),
        key=key,
        at=cash.observed_at,
    )


def _slip_bank(db: Session, tenant_id: UUID, cash: Any) -> str | None:
    """The bank of the statement line this transfer slip was accepted against."""
    if cash.source is not ConfirmationSource.TRANSFER_PROOF:
        return None
    proof_id = accepted_slip_v1(
        db, scope=TenantScope(tenant_id), external_reference=cash.external_reference
    )
    if proof_id is None:
        return None
    return noted_bank(db, tenant_id, f"payments.transfer:{proof_id}") or None


def _execute(
    db: Session,
    scope: TenantScope,
    command: SettleConfirmationV1,
    plan: _Plan,
    instance_id: UUID,
    *,
    recheck: bool,
) -> _Result | SettleInstance:
    cash = plan.cash
    account_id = plan.target.billing_account_id
    settlement_id = run_billing(
        db,
        scope,
        "billing.payment.receive",
        AcceptSettlementV2(
            scope=scope,
            billing_account_id=account_id,
            source_system="payments:" + cash.provider_type,
            source_settlement_key=cash.external_reference,
            source_version="1",
            amount=cash.confirmed,
            occurred_at=cash.observed_at,
            observed_at=cash.observed_at,
            confirmation_evidence=_EVIDENCE[cash.source.value],
            funding_lane=SettlementFundingLane.AVAILABLE_CREDIT,
            paid_by=paid_by_another(db, scope=scope, reference=cash.external_reference),
            # a transfer found on a statement line came into that bank
            cash_destination_ref=_slip_bank(db, scope.tenant_id, cash),
        ),
        key=f"settle:{command.confirmation_id}:receive",
        at=cash.observed_at,
        ports=BillingPorts(
            confirmation_evidence=frozenset(
                _EVIDENCE[s]
                for s in plan.policy.accepted_confirmation_sources
                if s in _EVIDENCE
            )
        ),
    )
    if recheck:
        # The account lock is now held, so a duplicate that won the race has
        # committed. Its row is the answer; Billing's acceptance replayed.
        winner = _find(db, scope.tenant_id, confirmation_id=command.confirmation_id)
        if winner is not None:
            return winner

    applied: list[UUID] = []

    # Accepted deductions first: the whole-invoice test is made against what
    # remains owing after cash-equivalents (cash + accepted deductions).
    discharge_refs: list[str] = []
    for index, wht in enumerate(confirmation_deductions(command)):
        try:
            discharge = _accept_deduction(
                db,
                scope,
                wht,
                account_id,
                cash,
                settlement_id,
                key=f"settle:{command.confirmation_id}:tax:{index}",
            )
        except Exception as exc:
            # Name which deduction failed (position and component, no amounts);
            # the owner's code and type are untouched.
            exc.add_note(
                f"deduction {index} component "
                f"{getattr(wht.tax_evidence, 'component_ref', None)}"
            )
            raise
        discharge_refs.append(str(discharge))

    def pay_whole(
        document_id: UUID, outstanding: Money, *, named: bool = False
    ) -> str | None:
        """Pay ``document_id`` whole from the balance, or leave it untouched.

        Returns None when paid, or the Billing code when the document does not
        fit. Billing runs the draw atomically (its idempotency wrapper owns a
        savepoint), so a refusal leaves no effect. Any other refusal propagates.
        """
        try:
            source_ref = f"money-flows:settle:{instance_id}:{document_id}"
            run_billing(
                db,
                scope,
                "billing.payment.spread",
                ApplyAvailableCreditCommand(
                    billing_account_id=account_id,
                    document_id=document_id,
                    amount=outstanding,
                    occurred_at=cash.observed_at,
                    source_ref=source_ref,
                    named_payment=named,
                ),
                key=source_ref,
                at=cash.observed_at,
            )
        except BillingRuleViolation as exc:
            if exc.code not in _DOES_NOT_FIT:
                raise
            return exc.code
        applied.append(document_id)
        return None

    state, reason = plan.settle(
        _Received(
            db,
            scope,
            command,
            plan,
            instance_id,
            account_id,
            settlement_id,
            pay_whole,
        )
    )
    return _Result(state, reason, settlement_id, tuple(discharge_refs), tuple(applied))


@dataclass(frozen=True, slots=True)
class _Received:
    """Money that is received and not yet applied. ``pay_whole`` pays one
    document and keeps what it paid for the outcome."""

    db: Session
    scope: TenantScope
    command: SettleConfirmationV1
    plan: _Plan
    instance_id: UUID
    account_id: UUID
    settlement_id: UUID
    pay_whole: Callable[..., str | None]


def apply_money(got: _Received) -> tuple[SettleState, str | None]:
    """What the money of an invoice payment or a deposit does: the one named
    invoice, then by the deposit setting the others, oldest due first."""
    db, scope, command, plan = got.db, got.scope, got.command, got.plan
    account_id, settlement_id = got.account_id, got.settlement_id
    pay_whole, cash = got.pay_whole, plan.cash
    state = SettleState.SETTLED
    reason: str | None = None
    pay_others = plan.policy.deposit_application is DepositApplication.OLDEST_DUE_FIRST
    bound_id = plan.target.bound_document_id
    order_id = _order_of(plan.intent.target_reference)
    if order_id is not None:
        # money for an order is its deposit: what is more than it needs, and
        # money for an order that no longer waits, stays unused
        pay_others = False
        reason = _deposit_on_order(
            db, scope, account_id, order_id, settlement_id, cash, command
        )
        if reason is not None:
            state = SettleState.UNAPPLIED
    period_id = _named_by(plan.intent.target_reference, NEXT_TARGET)
    if period_id is not None:
        # money added for the next period: held for it where it still waits;
        # otherwise it stays unused money, with nothing for staff to do
        pay_others = False
        # a fault here must not refuse the booking: the money stays unused
        try:
            with conflict_savepoint(db):
                _hold_period(db, scope, account_id, period_id, cash, command)
        except Exception:
            _log.exception("could not set money aside for period %s", period_id)
    if (
        not plan.policy.differing_amount_pays
        and cash.confirmed != plan.intent.requested
    ):
        bound_id, pay_others = None, False
    if bound_id is not None:
        try:
            exposure = get_document_exposure(db, scope=scope, document_id=bound_id)
        except BillingRuleViolation:
            exposure = None
        if exposure is None:
            state, reason = SettleState.UNAPPLIED, "bound_document_unreadable"
            pay_others = False
        elif (
            exposure.billing_account_id != account_id
            or exposure.collectible_receivable.currency != cash.confirmed.currency
            or not exposure.collectible_receivable.is_positive
        ):
            state, reason = SettleState.UNAPPLIED, "bound_document_not_collectible"
            pay_others = False
        else:
            # Whole or nothing. A short payment stays as balance and the
            # invoice stays open: the instance is SETTLED (cash accepted, the
            # remainder sits as available credit) with nothing applied. Whole
            # is what the payer is asked for: less what waits to be credited.
            owing = still_to_pay(db, scope=scope, document_id=bound_id)
            # D-765: money that brings the tax they were to keep back too pays
            # all that is open, and nothing is waited for any more
            all_open = _with_kept_back(db, scope, bound_id, owing)
            if all_open != owing and cash.confirmed >= all_open:
                owing = all_open
            # this money names the invoice: does it bring all still to pay?
            named = owing.is_positive and cash.confirmed >= owing
            if owing.is_positive and pay_whole(bound_id, owing, named=named):
                pay_others = False  # nothing is "excess" if the invoice is unpaid
    if is_chosen(plan.intent.target_reference):
        # the payer named the invoices: those, oldest due first, whole only;
        # no other invoice, and what is left stays unused
        named = set(plan.intent.chosen_document_ids)
        documents = _walk_open_documents(db, scope, account_id, cash.confirmed.currency)
        if documents is None:
            state, reason = SettleState.UNAPPLIED, "open_documents_unreadable"
        elif plan.policy.differing_amount_pays or (
            cash.confirmed == plan.intent.requested
        ):
            brought = cash.confirmed.amount

            def pay_named(document: OpenReceivableDocumentV1) -> str | None:
                nonlocal brought
                owing = document.collectible_receivable
                code = pay_whole(
                    document.document_id, owing, named=brought >= owing.amount
                )
                if code is None:
                    brought -= owing.amount
                return code

            chosen = [d for d in documents if d.document_id in named]
            # D-765: only where the money covers all that is open on all of
            # them, so bringing one's tax can't leave another unpaid
            whole = [
                replace(
                    d,
                    collectible_receivable=_with_kept_back(
                        db, scope, d.document_id, d.collectible_receivable
                    ),
                )
                if withholding_waiting(db, scope=scope, document_id=d.document_id)
                else d
                for d in chosen
            ]
            if brought >= sum(
                (d.collectible_receivable.amount for d in whole), Decimal(0)
            ):
                chosen = whole
            _pay_in_order(chosen, pay_named)
    elif pay_others:
        documents = _walk_open_documents(db, scope, account_id, cash.confirmed.currency)
        if documents is None:
            state, reason = SettleState.UNAPPLIED, "open_documents_unreadable"
        else:
            _pay_in_order(
                _shown(db, scope, account_id, documents),
                lambda d: pay_whole(d.document_id, d.collectible_receivable),
                skip=bound_id,
            )
    return state, reason


def _reversal_is_enough(*_: object) -> None:
    """Taking such money back is Billing's reversal of the settlement, which
    undoes what it paid and frees what was set aside."""


#: What this module's money is for.
PURPOSES = tuple(
    Purpose(code, label, needs, None, apply_money, _reversal_is_enough)
    for code, label, needs in (
        ("INVOICE_SETTLEMENT", "Paying an invoice", True),
        ("SERVICE_FEE", "Service fee", True),
        ("ACCOUNT_CREDIT_DEPOSIT", "Money added, or for chosen invoices", False),
    )
)


def _hold_period(
    db: Session,
    scope: TenantScope,
    account_id: UUID,
    period_id: UUID,
    cash: Any,
    command: SettleConfirmationV1,
) -> None:
    """Asked under the account's lock, and held in the save that books it."""
    owner = period_owner()
    if owner is None:
        return
    tenant_id = _tenant(scope)
    owed = owner.owed(db, tenant_id, period_id)
    if (
        owed is None
        or not owed.waiting
        or owed.billing_account_id != account_id
        or owed.total.currency != cash.confirmed.currency
        or free_to_hold(db, scope, account_id) < owed.total.amount
    ):
        owner.not_held(db, tenant_id, period_id)
        return
    hold_id = hold_next_period(
        db,
        scope,
        owed,
        key=f"settle:{command.confirmation_id}:period",
        at=cash.observed_at,
    )
    owner.held(db, tenant_id, period_id, hold_id)


def _order_of(target_reference: str | None) -> UUID | None:
    return _named_by(target_reference, ORDER_TARGET)


def _named_by(target_reference: str | None, target: str) -> UUID | None:
    kind, _, value = (target_reference or "").partition(":")
    if f"{kind}:" != target:
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


def _deposit_on_order(
    db: Session,
    scope: TenantScope,
    account_id: UUID,
    order_id: UUID,
    settlement_id: UUID,
    cash: Any,
    command: SettleConfirmationV1,
) -> str | None:
    """Asked under the account's lock, so two payments for one order come one
    after the other. Returns why nothing was set aside."""
    owed = order_owed(db, _tenant(scope), order_id)
    if (
        owed is None
        or not owed.waiting
        or owed.billing_account_id != account_id
        or owed.owing.currency != cash.confirmed.currency
        or not owed.owing.is_positive
    ):
        return "order_not_waiting"
    amount = min(cash.confirmed, owed.owing)
    # billing sets aside only a whole payment; what is more than the order lacks
    # is freed in the same save (D-605)
    claim_id = hold_for_order(
        db,
        scope,
        account_id,
        settlement_id,
        cash.confirmed,
        order_id,
        key=f"settle:{command.confirmation_id}:hold",
        at=cash.observed_at,
    )
    if cash.confirmed > amount:
        pass_on(
            db,
            scope,
            order_id,
            claim_id,
            cash.confirmed - amount,
            ref=EXCESS,
            right="billing.earmark.hold",  # who sets it aside frees what is over
        )
    queue_telling(
        db,
        _tenant(scope),
        TellOrderArgs(
            what="paid",
            order_id=order_id,
            settlement_id=settlement_id,
            amount=str(amount.amount),
            currency_code=amount.currency.code,
            confirmation_id=command.confirmation_id,
            intent_reference=command.intent_reference,
        ),
    )
    return None


# --------------------------------------------------------------------------
# Persistence of the outcome
# --------------------------------------------------------------------------
def _insert(
    db: Session,
    tenant_id: UUID,
    instance_id: UUID,
    command: SettleConfirmationV1,
    *,
    intent_id: UUID,
    policy_version: str,
    state: SettleState,
    reason_code: str | None,
    account_id: UUID | None,
    settlement_id: UUID | None,
    discharge_refs: tuple[str, ...],
    actor_ref: str | None,
) -> SettleInstance:
    row = SettleInstance(
        id=instance_id,
        tenant_id=tenant_id,
        state=state.value,
        reason_code=reason_code,
        policy_version=policy_version,
        definition_version=SETTLE_DEFINITION_VERSION,
        version=0,
        actor_ref=actor_ref,
        confirmation_id=command.confirmation_id,
        intent_id=intent_id,
        billing_account_id=account_id,
        settlement_id=settlement_id,
        withholding_discharge_ref=discharge_refs[0] if discharge_refs else None,
        withholding_discharge_list_ref=list(discharge_refs) or None,
    )
    db.add(row)
    db.flush()
    _emit(db, row)
    return row


def _advance(
    db: Session,
    row: SettleInstance,
    *,
    policy_version: str,
    state: SettleState,
    reason_code: str | None,
    account_id: UUID | None,
    settlement_id: UUID | None,
    discharge_refs: tuple[str, ...],
    actor_ref: str | None,
) -> None:
    if not settle_transition_allowed(SettleState(row.state), state):
        raise SettleRefused("transition_not_allowed")
    row.state = state.value
    row.reason_code = reason_code
    row.policy_version = policy_version
    row.billing_account_id = account_id
    row.settlement_id = settlement_id
    row.withholding_discharge_ref = discharge_refs[0] if discharge_refs else None
    row.withholding_discharge_list_ref = list(discharge_refs) or None
    row.actor_ref = actor_ref
    row.version = row.version + 1
    db.flush()
    _emit(db, row)


# --------------------------------------------------------------------------
# Public commands
# --------------------------------------------------------------------------
def settle_confirmation(
    db: Session,
    *,
    scope: TenantScope,
    command: SettleConfirmationV1,
    ports: SettlePorts,
) -> SettleOutcomeV1:
    """Settle one confirmed payment in the caller's transaction.

    See the module docstring for the assembly contract: replay first, one row
    written at the outcome, owner exceptions propagate, and a
    ``uq_settle_instances_confirmation`` violation is a replay of the winner.
    """
    tenant_id = _tenant(scope)
    existing = _find(db, tenant_id, confirmation_id=command.confirmation_id)
    if existing is not None:
        return _outcome(existing, replayed=True)
    instance_id = instance_id_for(scope, command.confirmation_id)
    prepared = _prepare(db, scope, command, ports)
    if isinstance(prepared, _Refusal):
        row = _insert(
            db,
            tenant_id,
            instance_id,
            command,
            intent_id=prepared.intent_id,
            policy_version=prepared.policy_version,
            state=SettleState.REFUSED,
            reason_code=_check_code(prepared.code),
            account_id=None,
            settlement_id=None,
            discharge_refs=(),
            actor_ref=None,
        )
        return _outcome(row, replayed=False)
    result = _execute(db, scope, command, prepared, instance_id, recheck=True)
    if isinstance(result, SettleInstance):
        return _outcome(result, replayed=True)
    row = _insert(
        db,
        tenant_id,
        instance_id,
        command,
        intent_id=prepared.cash.intent_id,
        policy_version=prepared.policy.version,
        state=result.state,
        reason_code=result.reason_code,
        account_id=prepared.target.billing_account_id,
        settlement_id=result.settlement_id,
        discharge_refs=result.discharge_refs,
        actor_ref=None,
    )
    return _outcome(row, replayed=False, applied=result.applied)


def record_settle_refusal(
    db: Session,
    *,
    scope: TenantScope,
    command: SettleConfirmationV1,
    ports: SettlePorts,
    refusal_code: str,
    actor_ref: str | None = None,
) -> SettleOutcomeV1:
    """Persist the attention row for an owner refusal, in a NEW transaction.

    Call it after the failed transaction rolled back. It checks for an existing
    instance first and never touches one that is not ``refused``; a ``refused``
    instance only has its reason updated. A lost insert race raises the
    confirmation uniqueness violation, which is a replay for the caller.
    """
    tenant_id = _tenant(scope)
    code = _check_code(refusal_code)
    existing = _find(db, tenant_id, confirmation_id=command.confirmation_id, lock=True)
    if existing is not None:
        if existing.state == SettleState.REFUSED.value and existing.reason_code != code:
            _advance(
                db,
                existing,
                policy_version=existing.policy_version,
                state=SettleState.REFUSED,
                reason_code=code,
                account_id=None,
                settlement_id=None,
                discharge_refs=(),
                actor_ref=actor_ref or existing.actor_ref,
            )
            return _outcome(existing, replayed=False)
        return _outcome(existing, replayed=True)
    cash = get_confirmed_cash_v1(
        db, scope=scope, query=GetConfirmedCashV1(command.confirmation_id)
    )
    policy = ports.policy.read(db, scope=scope)
    row = _insert(
        db,
        tenant_id,
        instance_id_for(scope, command.confirmation_id),
        command,
        intent_id=cash.intent_id,
        policy_version=policy.version,
        state=SettleState.REFUSED,
        reason_code=code,
        account_id=None,
        settlement_id=None,
        discharge_refs=(),
        actor_ref=actor_ref,
    )
    return _outcome(row, replayed=False)


def retry_settle(
    db: Session,
    *,
    scope: TenantScope,
    instance_id: UUID,
    expected_version: int,
    actor_ref: str,
    command: SettleConfirmationV1,
    ports: SettlePorts,
) -> SettleOutcomeV1:
    """Retry a ``refused`` instance. No other state may be retried.

    Checks ``expected_version`` before any owner call, then re-pins the policy:
    no money has moved for a refused instance. A repeat refusal advances the row
    to the new reason; an owner exception propagates and the caller rolls back
    (then may call ``record_settle_refusal``). ``actor_ref`` is an opaque audit
    reference.

    Lock order: the Billing account before this row, as on every road of this
    module. The account is known only after the reads of ``_prepare``, so the
    row is read unlocked first, then locked behind the account and checked
    again.
    """
    tenant_id = _tenant(scope)
    if not actor_ref or not actor_ref.strip():
        raise SettleRefused("actor_required")

    def refused_row(*, lock: bool) -> SettleInstance:
        statement = select(SettleInstance).where(
            SettleInstance.tenant_id == tenant_id, SettleInstance.id == instance_id
        )
        if lock:
            statement = statement.with_for_update()
        row = db.execute(
            statement.execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if row is None:
            raise SettleRefused("instance_not_found")
        if row.version != expected_version:
            raise SettleRefused("stale_version")
        if row.state != SettleState.REFUSED.value:
            raise SettleRefused("retry_not_allowed")
        if row.confirmation_id != command.confirmation_id:
            raise SettleRefused("confirmation_mismatch")
        return row

    refused_row(lock=False)
    prepared = _prepare(db, scope, command, ports)
    if not isinstance(prepared, _Refusal):
        account_id = prepared.target.billing_account_id
        get_funding_availability(
            db, scope=scope, request=GetFundingAvailabilityV1(scope, account_id)
        )  # account lock, before the row
    row = refused_row(lock=True)
    if isinstance(prepared, _Refusal):
        _advance(
            db,
            row,
            policy_version=prepared.policy_version,
            state=SettleState.REFUSED,
            reason_code=_check_code(prepared.code),
            account_id=None,
            settlement_id=None,
            discharge_refs=(),
            actor_ref=actor_ref,
        )
        return _outcome(row, replayed=False)
    result = _execute(db, scope, command, prepared, row.id, recheck=False)
    if isinstance(result, SettleInstance):  # unreachable without a recheck
        raise SettleRefused("unexpected_replay")
    _advance(
        db,
        row,
        policy_version=prepared.policy.version,
        state=result.state,
        reason_code=result.reason_code,
        account_id=prepared.target.billing_account_id,
        settlement_id=result.settlement_id,
        discharge_refs=result.discharge_refs,
        actor_ref=actor_ref,
    )
    return _outcome(row, replayed=False, applied=result.applied)


def settle_again(
    db: Session,
    *,
    scope: TenantScope,
    command: SettleConfirmationV1,
    ports: SettlePorts,
    actor_ref: str,
) -> SettleOutcomeV1:
    """Settle one confirmation that was refused, or that never got a row."""
    row = _find(db, _tenant(scope), confirmation_id=command.confirmation_id)
    if row is None:
        return settle_confirmation(db, scope=scope, command=command, ports=ports)
    return retry_settle(
        db,
        scope=scope,
        instance_id=row.id,
        expected_version=row.version,
        actor_ref=actor_ref,
        command=command,
        ports=ports,
    )


def receive_unused(
    db: Session,
    *,
    scope: TenantScope,
    billing_account_id: UUID,
    provider: str,
    reference: str,
    amount: Money,
    at: datetime,
    evidence: str = "provider_settled",
    another_payment: str = "",
    bank: str = "",
) -> UUID:
    """Keep a provider's payment on an account, applied to nothing.

    The same source names as a settled confirmation, so the same money is never
    accepted twice and the money check sees it."""
    return run_billing(
        db,
        scope,
        "billing.payment.receive",
        AcceptSettlementV2(
            scope=scope,
            billing_account_id=billing_account_id,
            source_system=f"payments:{provider}",
            source_settlement_key=reference,
            source_version="1",
            amount=amount,
            occurred_at=at,
            observed_at=at,
            confirmation_evidence=evidence,
            funding_lane=SettlementFundingLane.AVAILABLE_CREDIT,
            another_payment=another_payment,
            paid_by=paid_by_another(db, scope=scope, reference=reference),
            cash_destination_ref=bank or None,
        ),
        key=f"unused:{provider}:{reference}",
        at=at,
        ports=BillingPorts(confirmation_evidence=frozenset({evidence})),
    )


def apply_balance_on_invoice_issued(
    db: Session,
    *,
    scope: TenantScope,
    request: InvoiceIssuedV1,
    ports: SettlePorts,
) -> BalanceAppliedOutcomeV1:
    """GAP-3: the balance pays whole open invoices when a postpaid invoice issues.

    Runs the same pass as a deposit (``_pay_in_order``: every open invoice of the
    account, oldest due first, whole only, misfits skipped) in the caller's
    transaction. Order: read the account from the invoice, take the Billing
    account lock first (``get_funding_availability``, as F2 does), then read every
    gate fresh. A business no-op posts nothing and returns a quiet outcome whose
    ``reason_code`` names it. A technical or owner failure RAISES and writes
    nothing: no attention row, no event. The caller rolls back and its event
    delivery retries; the deterministic source references make a retry, or the
    next invoice or deposit pass, complete the work without paying twice.

    Applications are dated the later of this invoice's issue date, the paid
    invoice's issue date and the newest cash received since those dates (spent
    or not), read from Billing's account statement; flows reads no clock. The
    source reference carries the document's Billing ``source_version``, so a
    replay of the same state posts nothing while a reversal (a new version)
    can be paid again. Faults raise ``BalancePassFailed``; Billing exceptions
    propagate unchanged. Both are retryable.
    """
    return _balance_pass(
        db,
        scope=scope,
        ports=ports,
        trigger=request.document_id,
        expected_account=None,
        not_before=None,
        ref_prefix=f"money-flows:settle:issue:{request.document_id}",
    )


#: Per installation, off until switched on.
RECEIVED_MONEY_PAYS = SettingSpec(
    domain=SettingDomain("money_flows"),
    key="received_money_pays_invoices",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Received money pays the oldest invoices by itself; money that came in "
    "before this is switched on waits for Use unused money",
)
register_specs([RECEIVED_MONEY_PAYS])


def apply_balance_on_money_received(
    db: Session,
    *,
    scope: TenantScope,
    billing_account_id: UUID,
    settlement_id: UUID,
    ports: SettlePorts,
) -> BalanceAppliedOutcomeV1:
    """Money that came in by hand, from a statement or a file pays the account's
    open invoices: the same pass a new invoice gets."""
    _tenant(scope)
    # it moves money also with charging off, so a company switches it on
    if not resolve(db, RECEIVED_MONEY_PAYS, tenant_id=scope.tenant_id):
        return BalanceAppliedOutcomeV1(billing_account_id, (), "switched_off")
    available = get_funding_availability(
        db, scope=scope, request=GetFundingAvailabilityV1(scope, billing_account_id)
    ).unrestricted  # account lock
    documents = _walk_open_documents(db, scope, billing_account_id, available.currency)
    if documents is None:
        raise BalancePassFailed("open_documents_unreadable")
    if not documents:
        return BalanceAppliedOutcomeV1(billing_account_id, (), "no_open_invoice")
    since = first_default_terms_from(db, scope=scope)

    def postpaid(at: datetime) -> bool | None:
        try:
            terms = get_effective_account_terms(
                db, scope=scope, account_id=billing_account_id, at=at
            )
        except BillingRuleViolation as error:
            # an account that says all its own terms needs no default (D-708)
            if error.code != "billing.terms_default_missing":
                raise
            return None
        return terms.contract_type.value == _POSTPAID

    recorded = settlement_recorded_at(db, scope=scope, settlement_id=settlement_id)
    now_postpaid = postpaid(recorded if since is None else max(recorded, since))
    if now_postpaid is None:
        return BalanceAppliedOutcomeV1(billing_account_id, (), "terms_missing")

    # each invoice by itself: after use on its own day or on the day the money is
    # recorded. One whose own day isn't known (before the first terms): nothing by
    # itself, and the money check lists it for a person.
    def pays(issued_at: datetime) -> bool:
        if since is not None and issued_at < since:
            return False
        then = postpaid(issued_at)
        return then is not None and (now_postpaid or then)

    payable = {d.document_id for d in documents if pays(d.issued_at)}
    if not payable:
        older = since is not None and any(d.issued_at < since for d in documents)
        return BalanceAppliedOutcomeV1(
            billing_account_id,
            (),
            "invoice_before_first_terms" if older else "account_not_postpaid",
        )
    # the oldest issued: every payment is then dated by its own invoice
    oldest = min(
        (d for d in documents if d.document_id in payable),
        key=lambda d: (d.issued_at, str(d.document_id)),
    )
    return _balance_pass(
        db,
        scope=scope,
        ports=ports,
        trigger=oldest.document_id,
        expected_account=billing_account_id,
        not_before=None,
        ref_prefix=f"money-flows:settle:received:{settlement_id}",
        payable=frozenset(payable),
    )


def apply_balance_on_withholding_accepted(
    db: Session,
    *,
    scope: TenantScope,
    request: WithholdingAcceptedV1,
    ports: SettlePorts,
) -> BalanceAppliedOutcomeV1:
    """C2b/MED-2: the balance pays whole open invoices once a deduction is accepted.

    A withholding certificate that arrives after the cash is accepted by calling
    Billing's ``accept_withholding_discharge`` directly (a Payments confirmation
    cannot be zero), so no settle pass follows it. This runs the very same full
    pass as ``apply_balance_on_invoice_issued`` (same lock-first order, same
    gates, same whole-only, oldest-due-first, skip-misfit rule) for the account
    of the discharged document. Nothing is wired here: the assembly routes
    Billing's accepted fact to it.

    The trigger is verified against Billing, not trusted. Before the account
    lock this re-reads the discharge with ``get_withholding_discharge_record``
    and raises ``BalancePassFailed`` when it is a reversal row
    (``withholding_trigger_is_reversal``), when its account is not the request's
    (``document_account_mismatch``), when its document is not the request's
    (``withholding_trigger_mismatch``) or when ``accepted_at`` is not Billing's
    ``recorded_at`` instant (``withholding_instant_mismatch``; a naive value
    never matches). The request keeps its published shape; its values are only
    checked. The assembly routes only accepted discharges (no
    ``reverses_discharge_id``); a reversal fact used as a trigger is refused
    ``withholding_trigger_is_reversal`` and must not be routed here.

    Dating: each application is at the later of the usual dating rule (the
    invoice issue dates and the newest cash since) and the later of Billing's
    ``recorded_at`` (the instant it accepted the discharge) and the discharge's
    ledger ``occurred_at``, so a payment is never dated before the deduction
    that made the invoice fit nor before the discharge's ledger date.
    Idempotent: the source reference carries the discharge id and the document's
    Billing ``source_version``, a replay finds the invoice already paid, and a
    refused draw leaves no record. A discharge naming another account than the
    document's raises ``BalancePassFailed("document_account_mismatch")``. A
    discharge whose original was reversed later is not special-cased: Billing's
    fresh gates decide.
    """
    _tenant(scope)
    record = get_withholding_discharge_record(
        db, scope=scope, discharge_id=request.discharge_id
    )
    if record.reverses_discharge_id is not None:
        raise BalancePassFailed("withholding_trigger_is_reversal")
    if record.billing_account_id != request.billing_account_id:
        raise BalancePassFailed("document_account_mismatch")
    if record.document_id != request.document_id:
        raise BalancePassFailed("withholding_trigger_mismatch")
    if request.accepted_at != record.recorded_at:
        raise BalancePassFailed("withholding_instant_mismatch")
    return _balance_pass(
        db,
        scope=scope,
        ports=ports,
        trigger=request.document_id,
        expected_account=request.billing_account_id,
        not_before=max(record.recorded_at, record.occurred_at),
        ref_prefix=(
            f"money-flows:settle:wht:{request.discharge_id}:{request.document_id}"
        ),
    )


def apply_balance_on_withholding_released(
    db: Session,
    *,
    scope: TenantScope,
    request: WithholdingReleasedV1,
    ports: SettlePorts,
) -> BalanceAppliedOutcomeV1:
    """Q-F: the balance pays whole open invoices once expected withholding is released.

    A staff release (Billing's ``release_withholding_component``) raises the
    cash the invoice requires, so a document that did not fit before may fit the
    balance now. This runs the very same full pass as
    ``apply_balance_on_invoice_issued`` (account lock first, same gates, whole
    only, oldest due first, misfits skipped). The assembly calls it from
    delivery of ``billing.withholding.released.v1`` in a NEW transaction, never
    inside the release transaction; a failure raises and delivery retries. The
    next deposit or invoice-issue pass would pay the invoice anyway.

    The trigger is verified against Billing, not trusted. Before the account
    lock this re-reads the release with ``get_withholding_release`` and raises
    ``BalancePassFailed`` when it is an undo row
    (``withholding_trigger_is_reversal``), when its account is not the request's
    (``document_account_mismatch``), when its document is not the request's
    (``withholding_trigger_mismatch``) or when ``released_at`` is not Billing's
    ``recorded_at`` instant (``withholding_instant_mismatch``; a naive value
    never matches). The request keeps its published shape; its values are only
    checked.

    Dating: the later of the usual dating rule and Billing's ``recorded_at``,
    so a payment never predates the decision. The source reference carries the
    release id and the document's Billing ``source_version`` and cannot collide
    with the issue or deposit references. A release that was undone later is
    not special-cased: Billing's fresh gates decide.
    """
    _tenant(scope)
    release = get_withholding_release(db, scope=scope, release_id=request.release_id)
    if release.reverses_release_id is not None:
        raise BalancePassFailed("withholding_trigger_is_reversal")
    if release.billing_account_id != request.billing_account_id:
        raise BalancePassFailed("document_account_mismatch")
    if release.document_id != request.document_id:
        raise BalancePassFailed("withholding_trigger_mismatch")
    if request.released_at != release.recorded_at:
        raise BalancePassFailed("withholding_instant_mismatch")
    return _balance_pass(
        db,
        scope=scope,
        ports=ports,
        trigger=request.document_id,
        expected_account=request.billing_account_id,
        not_before=release.recorded_at,
        ref_prefix=(
            f"money-flows:settle:release:{request.release_id}:{request.document_id}"
        ),
    )


def _put_goodwill(
    db: Session,
    scope: TenantScope,
    goodwill: Sequence[Any],
    documents: Sequence[OpenReceivableDocumentV1],
    bases: dict[UUID, datetime],
    ref_prefix: str,
) -> list[UUID]:
    """Loose goodwill on the open invoices, oldest due first, in part if need be."""
    left = {one.grant_id: one for one in goodwill}
    amounts = {one.grant_id: one.available for one in goodwill}
    put: list[UUID] = []
    for document in documents:
        owing = document.collectible_receivable
        open_amount = owing.amount
        for grant_id, one in left.items():
            amount = min(amounts[grant_id], open_amount)
            if amount <= 0:
                continue
            ref = f"{ref_prefix}:goodwill:{grant_id}:{document.document_id}"
            at = max(bases[document.document_id], one.occurred_at)
            run_billing(
                db,
                scope,
                "billing.goodwill.use",
                ApplyNonCashCredit(
                    scope,
                    grant_id,
                    document.document_id,
                    ref,
                    "money_flows",
                    ref,
                    str(document.source_version),
                    actor_of(db),
                    ref,
                    at,
                    Money(amount, owing.currency),
                ),
                key=ref,
                at=at,
            )
            amounts[grant_id] -= amount
            open_amount -= amount
            if document.document_id not in put:
                put.append(document.document_id)
    return put


def _balance_pass(
    db: Session,
    *,
    scope: TenantScope,
    ports: SettlePorts,
    trigger: UUID,
    expected_account: UUID | None,
    not_before: datetime | None,
    ref_prefix: str,
    payable: frozenset[UUID] | None = None,
) -> BalanceAppliedOutcomeV1:
    """The one full balance pass behind invoice issue and an accepted deduction.

    ``payable``, for received money: only these invoices, already judged by their
    terms; without it the trigger's terms judge the whole pass."""
    _tenant(scope)
    account_id = get_document_exposure(
        db, scope=scope, document_id=trigger
    ).billing_account_id  # immutable, so this read before the lock is safe
    if expected_account is not None and expected_account != account_id:
        raise BalancePassFailed("document_account_mismatch")
    availability = get_funding_availability(
        db, scope=scope, request=GetFundingAvailabilityV1(scope, account_id)
    )  # account lock

    def done(
        reason: str | None, applied: tuple[UUID, ...] = ()
    ) -> BalanceAppliedOutcomeV1:
        return BalanceAppliedOutcomeV1(account_id, applied, reason)

    policy = ports.policy.read(db, scope=scope)
    if policy.deposit_application is not DepositApplication.OLDEST_DUE_FIRST:
        return done("deposit_application_off")
    exposure = get_document_exposure(db, scope=scope, document_id=trigger)
    if exposure.billing_account_id != account_id:
        raise BalancePassFailed("document_account_mismatch")
    if not still_to_pay(db, scope=scope, document_id=trigger).is_positive:
        return done("invoice_not_open")
    currency = exposure.collectible_receivable.currency
    goodwill = loose_goodwill(
        db, scope=scope, billing_account_id=account_id, currency=currency.code
    )
    if not goodwill and not availability.unrestricted.is_positive:
        return done("no_balance")
    documents = _walk_open_documents(db, scope, account_id, currency)
    if documents is None:
        raise BalancePassFailed("open_documents_unreadable")
    issued = {d.document_id: d.issued_at for d in documents}
    if trigger not in issued:
        # Its balance is positive yet Billing does not list it: a fault, not a
        # no-op. Retry; never stay quiet.
        raise BalancePassFailed("invoice_missing_from_open_documents")
    # an invoice brought in from before the first default terms is judged by
    # those: the pass must not fail and leave the money unused
    if payable is None:
        since = first_default_terms_from(db, scope=scope)
        at = issued[trigger] if since is None else max(issued[trigger], since)
        try:
            terms = get_effective_account_terms(
                db, scope=scope, account_id=account_id, at=at
            )
        except BillingRuleViolation as error:
            # an account that says all its own terms needs no default (D-708)
            if error.code != "billing.terms_default_missing":
                raise
            return done("terms_missing")
        if terms.contract_type.value != _POSTPAID:
            return done("account_not_postpaid")
    else:
        documents = [d for d in documents if d.document_id in payable]

    # Dating: each application is at or after both invoice dates (``base``) and
    # at or after the newest cash received since then, spent or not. The window
    # opens at the earliest base; opening lots post no ``settlement_accepted``.
    bases = {d.document_id: max(issued[trigger], d.issued_at) for d in documents}
    newest_cash = newest_credit_at(
        db,
        scope,
        account_id,
        currency,
        min(bases.values()),
        kinds=_CASH_ACCEPTED,
    )

    applied: list[UUID] = []
    if goodwill:
        # goodwill first, by the same pass; money then takes what is still open
        applied += _put_goodwill(
            db,
            scope,
            goodwill,
            order_open_documents(_shown(db, scope, account_id, documents)),
            bases,
            ref_prefix,
        )
        if applied:
            documents = _walk_open_documents(db, scope, account_id, currency)
            if documents is None:
                raise BalancePassFailed("open_documents_unreadable")
            if payable is not None:
                documents = [d for d in documents if d.document_id in payable]
        if not availability.unrestricted.is_positive:
            return done(None if applied else "no_balance", tuple(applied))

    def pay(document: OpenReceivableDocumentV1) -> str | None:
        base = bases[document.document_id]
        occurred = base if newest_cash is None else max(base, newest_cash)
        if not_before is not None:
            occurred = max(occurred, not_before)
        try:
            source_ref = (
                f"{ref_prefix}:{document.document_id}:{document.source_version}"
            )
            run_billing(
                db,
                scope,
                "billing.payment.spread",
                ApplyAvailableCreditCommand(
                    billing_account_id=account_id,
                    document_id=document.document_id,
                    amount=document.collectible_receivable,
                    occurred_at=occurred,
                    source_ref=source_ref,
                ),
                key=source_ref,
                at=occurred,
            )
        except BillingRuleViolation as exc:
            if exc.code not in _DOES_NOT_FIT:
                raise
            return exc.code
        applied.append(document.document_id)
        return None

    _pay_in_order(_shown(db, scope, account_id, documents), pay)
    return done(None if applied else "no_invoice_fits", tuple(applied))


def get_settle_instance(
    db: Session,
    *,
    scope: TenantScope,
    instance_id: UUID | None = None,
    confirmation_id: UUID | None = None,
) -> SettleInstanceV1 | None:
    """Read one instance by id or by confirmation id (exactly one)."""
    tenant_id = _tenant(scope)
    if (instance_id is None) == (confirmation_id is None):
        raise ValueError("name exactly one of instance_id or confirmation_id")
    statement = select(SettleInstance).where(SettleInstance.tenant_id == tenant_id)
    if instance_id is not None:
        statement = statement.where(SettleInstance.id == instance_id)
    else:
        statement = statement.where(SettleInstance.confirmation_id == confirmation_id)
    row = db.execute(statement).scalar_one_or_none()
    return None if row is None else _view(row)


def list_settle_attention(
    db: Session,
    *,
    scope: TenantScope,
    after: SettleAttentionCursorV1 | None = None,
    limit: int = 100,
) -> tuple[SettleInstanceV1, ...]:
    """Instances needing a person (refused or unapplied), oldest first.

    Keyset paging on ``(created_at, id)``: pass a cursor built from the last
    instance of the previous page. Rows created in one transaction share a
    timestamp, so the id breaks the tie and no row is skipped or repeated.
    """
    tenant_id = _tenant(scope)
    statement = select(SettleInstance).where(
        SettleInstance.tenant_id == tenant_id,
        SettleInstance.state.in_(
            (SettleState.REFUSED.value, SettleState.UNAPPLIED.value)
        ),
    )
    if after is not None:
        statement = statement.where(
            or_(
                SettleInstance.created_at > after.created_at,
                and_(
                    SettleInstance.created_at == after.created_at,
                    SettleInstance.id > after.id,
                ),
            )
        )
    rows = db.execute(
        statement.order_by(SettleInstance.created_at, SettleInstance.id).limit(
            max(1, min(limit, 500))
        )
    ).scalars()
    return tuple(_view(row) for row in rows)


__all__ = [
    "CONFIRMATION_UNIQUE_CONSTRAINT",
    "REPLAY_CONSTRAINTS",
    "apply_balance_on_invoice_issued",
    "apply_balance_on_withholding_accepted",
    "apply_balance_on_withholding_released",
    "get_settle_instance",
    "instance_id_for",
    "is_settle_replay_conflict",
    "list_settle_attention",
    "order_open_documents",
    "record_settle_refusal",
    "retry_settle",
    "settle_confirmation",
]
