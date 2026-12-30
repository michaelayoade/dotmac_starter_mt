"""Health, audit and repair — the operator's surface over the ledgers.

Completes slice 2. Three things an integration control plane is useless without,
and each has one owner:

* **health** is DERIVED from the ledgers, never stored;
* **audit** is the KERNEL's platform ledger, adapted, never a third one;
* **repair** is explicit, authorised and evidenced — never automatic.

## Health is derived, and that is the whole design

A stored `health` column is a second writer over facts the ledgers already hold,
and it drifts the moment a worker dies between updating a delivery and updating
the summary. So `health_report` counts rows at read time. It is slower and it
cannot lie.

What it counts is chosen to answer "is anything silently stuck?", which is the
question a green dashboard usually fails to ask:

============================ =============================================
signal                       why it matters
============================ =============================================
``in_flight_expired``        a worker died holding a lease; the next sweep
                             or claim moves it to ``reconciliation_required``
                             (its provider outcome is unknown; never retried)
``retryable_overdue``        due in the past and still not attempted — the
                             dispatcher is not keeping up, or not running
``dead_letter``              gave up; needs a human
``reconciliation_required``  may have half-landed; needs a decision
``receipts_unprocessed``     arrived and verified, never acted on
``checkpoints_stale``        a poll has not advanced; the window between
                             cursors grows silently
============================ =============================================

## Repair resets the attempt budget, unlike the source

`dotmac_sub`'s `replay_delivery` returns a delivery to `pending` but leaves
`attempt_count` at the cap. A dead-lettered delivery replayed that way
dead-letters again on its first outcome — the replay is a no-op that looks like
an action. Here a replay resets the budget and records the prior count in the
audit event, because a replay IS an operator's decision to try again.

## Metrics are the same mechanism as health, answering a different question

`dispatch_metrics` sits beside `health_report` deliberately, and is derived at
read time for the identical reason: a stored gauge is a second writer over facts
the ledgers already hold, and it drifts the instant a worker dies between the
delivery update and the counter update.

The split between them is what each is FOR. `health_report` answers "is anything
silently stuck?" — a small set of attention signals an operator acts on.
`dispatch_metrics` answers "how is the queue behaving?" — depth, age, latency,
retries, failures, the continuous numbers a dashboard trends and an alert
thresholds. Merging them would give one object two audiences and force a
per-request latency scan on every health check.

**This module produces numbers; it does not export them.** There is no counter
registry, no scrape endpoint and no metrics client here — the same seam
`health_report` has always used, and the deployment (`dotmac_integrator`)
already owns the exporter. Adding one would put a second observability owner
inside a library that several assemblies compose, and would make this package
depend on whichever client the first adopter happened to prefer.

What this module DOES own is the NAMES. `DispatchMetrics.as_metrics()` returns
one flat mapping keyed by stable, language-neutral identifiers, so a dashboard
built against one deployment reads another one unchanged, and a rename is a
visible change to `METRIC_NAMES` rather than a silently-empty graph.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, cast
from uuid import UUID

from dotmac_integration.outcome_told import OWNERS_TO_REPEAT, owner_repeats
from dotmac_integration.planes import (
    PLATFORM,
    Delivery,
    Receipt,
    bindings,
    checkpoints,
    deliveries,
    installations,
    receipts,
    scope_of,
)
from dotmac_integration.policy import DEFAULT_POLICY, ExecutionPolicy

__all__ = [
    "AUDIT_ACTION_PREFIX",
    "METRIC_NAMES",
    "DispatchMetrics",
    "HealthReport",
    "NotRepairable",
    "dispatch_metrics",
    "health_report",
    "record_operation",
    "release_expired_leases",
    "replay_delivery",
    "replay_receipt",
]


class NotRepairable(RuntimeError):
    """This row is not in a state a repair command may move it from."""


#: Every audit action this module writes. A prefix, so integration operations
#: are greppable in one platform ledger beside every other platform action.
#:
#: The composed names are DECLARED on the module manifest (`audit_actions`), so
#: the vocabulary is reviewable in one place rather than inferred from string
#: concatenation scattered through this file. `test_integration_operations.py`
#: asserts the two agree — a prefix change that silently orphaned every
#: declaration would otherwise pass.
AUDIT_ACTION_PREFIX = "integration"


def record_operation(
    db: Any,
    *,
    action: str,
    entity_type: str,
    entity_id: str | None = None,
    actor_admin_id: UUID | None = None,
    details: dict[str, object] | None = None,
    tenant_id: UUID = PLATFORM,
) -> Any:
    """Write one audit event for an integration operation, in the trail of
    whoever owns the connection: an organisation's, or the platform's.

    An ADAPTER over `dotmac_kernel.audit.write_platform_audit_event`, for the
    same reason `idempotency` adapts the kernel's: the fleet has one platform
    audit ledger, and a module keeping its own would split the trail exactly
    when an incident needs it whole.

    The import is deferred — the kernel's audit module reaches persistence, and
    a top-level import would make this package unimportable without a
    configured database.
    """
    from dotmac_kernel.audit import write_audit_event, write_platform_audit_event

    if tenant_id != PLATFORM:
        actor = (details or {}).get("actor") or actor_admin_id
        about: dict[str, Any] = {
            "tenant_id": tenant_id,
            "action": f"{AUDIT_ACTION_PREFIX}.{action}",
            "entity_type": entity_type,
            "entity_id": entity_id,
            "details": details or {},
        }
        if actor:
            return write_audit_event(
                db, actor_type="user", actor_id=str(actor), **about
            )
        return write_audit_event(db, actor_type="system", **about)
    return write_platform_audit_event(
        db,
        actor_admin_id=actor_admin_id,
        action=f"{AUDIT_ACTION_PREFIX}.{action}",
        entity_type=entity_type,
        entity_id=entity_id,
        details=details or {},
    )


@dataclass(frozen=True, slots=True)
class HealthReport:
    """Counts, at one moment, derived from the ledgers."""

    in_flight_expired: int = 0
    retryable_overdue: int = 0
    dead_letter: int = 0
    reconciliation_required: int = 0
    receipts_unprocessed: int = 0
    checkpoints_stale: int = 0
    #: Records that failed and will be tried again, and those given up.
    records_failing: int = 0
    records_given_up: int = 0
    #: Lists nobody reads until resumed, and lists whose last attempt failed.
    lists_paused: int = 0
    lists_failing: int = 0
    #: Lists that are on and not paused and have had no success for longer than
    #: they may be behind, whatever the reason.
    lists_behind: int = 0

    @property
    def needs_attention(self) -> bool:
        """True when anything is stuck.

        `retryable_overdue` is included deliberately: a queue whose due work is
        in the past is not healthy just because nothing has failed yet.
        """
        return any(asdict(self).values())

    def as_dict(self) -> dict[str, int]:
        return asdict(self)


def health_report(
    db: Any,
    *,
    installation_id: UUID | None = None,
    now: datetime | None = None,
    stale_checkpoint_after_seconds: int = 24 * 60 * 60,
    tenant_id: UUID = PLATFORM,
) -> HealthReport:
    """Count what is stuck. Derived at read time — nothing here is stored."""
    from sqlalchemy import func, or_, select

    moment = now or datetime.now(UTC)
    outbox, inbox = deliveries(tenant_id), receipts(tenant_id)
    cursors = checkpoints(tenant_id)

    def _count(model: Any, *where: Any) -> int:
        query = select(func.count()).select_from(model)
        query = query.where(*_mine(model, tenant_id), *where)
        if installation_id is not None and hasattr(model, "installation_id"):
            query = query.where(model.installation_id == installation_id)
        elif installation_id is not None and model is cursors:
            held = bindings(tenant_id)
            query = query.where(
                model.capability_binding_id.in_(
                    select(held.id).where(held.installation_id == installation_id)
                )
            )
        return int(db.execute(query).scalar_one() or 0)

    def _behind() -> int:
        if tenant_id == PLATFORM:
            return 0
        held, connected = bindings(tenant_id), installations(tenant_id)
        return _count(
            cursors,
            cursors.paused_as.is_(None),
            cursors.success_due_by < moment,
            cursors.capability_binding_id.in_(
                select(held.id)
                .join(connected, connected.id == held.installation_id)
                .where(held.state == "enabled", connected.state == "enabled")
            ),
        )

    stale_before = datetime.fromtimestamp(
        moment.timestamp() - max(0, stale_checkpoint_after_seconds), tz=UTC
    )

    return HealthReport(
        in_flight_expired=_count(
            outbox,
            outbox.state == "in_flight",
            outbox.leased_until.is_not(None),
            outbox.leased_until < moment,
        ),
        retryable_overdue=_count(
            outbox,
            outbox.state.in_(("pending", "retryable")),
            outbox.next_attempt_at.is_not(None),
            outbox.next_attempt_at < moment,
        ),
        dead_letter=_count(outbox, outbox.state == "dead_letter"),
        reconciliation_required=_count(
            outbox, outbox.state == "reconciliation_required"
        ),
        receipts_unprocessed=_count(inbox, inbox.state.in_(("verified", "processing"))),
        records_failing=_count(inbox, inbox.state == "retryable"),
        records_given_up=_count(inbox, inbox.state == "dead_letter"),
        lists_paused=(
            0
            if tenant_id == PLATFORM
            else _count(cursors, cursors.paused_as.is_not(None))
        ),
        lists_failing=_count(cursors, cursors.attempt_count > 0),
        lists_behind=_behind(),
        checkpoints_stale=_count(
            cursors,
            or_(
                cursors.advanced_at.is_(None),
                cursors.advanced_at < stale_before,
            ),
        ),
    )


# ── Operational metrics ─────────────────────────────────────────────────────

#: Every metric name this module publishes, and the ONLY place they are spelled.
#:
#: Stable and language-neutral, because they are a cross-repository contract:
#: `dotmac_integrator`'s exporter, its dashboards and its alert rules all key on
#: these strings, and a rename that looks like tidying makes a production graph
#: read zero forever rather than fail. Same rule — and the same reason — as
#: `retention.REDACTION_MARKER`.
#:
#: Conventions, followed without exception so a name can be predicted:
#:
#: * `integration_outbound_*` for the delivery queue, `integration_inbound_*`
#:   for receipts, `integration_connector_*` for installation state. The plane a
#:   number describes is in the name, not in a comment beside the dashboard;
#: * a unit suffix wherever the value is not a plain count (`_seconds`);
#: * `_total` ONLY for a monotonic-by-nature lifetime count. A windowed or
#:   point-in-time number never carries it, because a dashboard that computes a
#:   rate over a gauge produces a plausible and completely wrong line.
METRIC_NAMES: Final[tuple[str, ...]] = (
    "integration_outbound_queue_depth",
    "integration_outbound_in_flight",
    "integration_outbound_in_flight_expired",
    "integration_outbound_oldest_queued_age_seconds",
    "integration_outbound_dispatch_latency_seconds_max",
    "integration_outbound_dispatch_latency_seconds_mean",
    "integration_outbound_delivered_window",
    "integration_outbound_retry_scheduled",
    "integration_outbound_retries_total",
    "integration_outbound_failed_total",
    "integration_outbound_reconciliation_required",
    "integration_inbound_receipts_unprocessed",
    "integration_connector_installations_quarantined",
)


def _mine(table: Any, tenant_id: UUID) -> tuple[Any, ...]:
    """The organisation's rows, also for a login that sees all of them."""
    return () if tenant_id == PLATFORM else (table.tenant_id == tenant_id,)


def _as_utc(moment: datetime) -> datetime:
    """A timezone-aware UTC datetime, whatever the driver handed back.

    SQLite returns naive datetimes for `DateTime(timezone=True)` columns while
    PostgreSQL returns aware ones, so an age computed without this is a
    `TypeError` on one backend and correct on the other — which is exactly the
    kind of defect that passes unit tests and fails in production.
    """
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class DispatchMetrics:
    """The outbound runtime's numbers at one moment. Derived, never stored."""

    #: Queued and not yet in flight — `pending` plus `retryable`. The number
    #: that grows when the dispatcher is halted, throttled or simply outrun.
    queue_depth: int = 0
    #: Claimed right now, lease still live. The dispatcher's real concurrency.
    in_flight: int = 0
    #: Claimed, lease expired. A worker died holding these.
    in_flight_expired: int = 0
    #: How long the oldest still-undelivered delivery has existed. Depth alone
    #: cannot distinguish a busy queue from a stalled one; age can.
    oldest_queued_age_seconds: float = 0.0
    #: Enqueue-to-delivered, over the policy's window. END TO END, not per
    #: attempt: it includes every retry and every backoff wait, because that is
    #: what the system on the other side experienced.
    dispatch_latency_seconds_max: float = 0.0
    dispatch_latency_seconds_mean: float = 0.0
    #: Deliveries completed inside the window — the denominator that makes the
    #: latency numbers readable (a max over two rows is not a percentile).
    delivered_window: int = 0
    #: Currently scheduled for another attempt. A gauge.
    retry_scheduled: int = 0
    #: Lifetime retries: every attempt after each delivery's first. Attempts
    #: minus deliveries-attempted, so one successful first try counts zero.
    retries_total: int = 0
    #: Gave up. Needs a human.
    failed_total: int = 0
    #: May have half-landed. Needs a decision, not a retry.
    reconciliation_required: int = 0
    #: Arrived, verified, not yet acted on.
    receipts_unprocessed: int = 0
    #: Installations the platform has stopped trusting. Nonzero means some
    #: portion of the queue is deliberately not moving — which is the fact that
    #: otherwise gets rediscovered from first principles at 3am.
    installations_quarantined: int = 0

    def as_metrics(self) -> dict[str, float]:
        """The flat, stably-named mapping an exporter renders.

        Keys are exactly `METRIC_NAMES`, in that order.
        """
        values: tuple[float, ...] = (
            self.queue_depth,
            self.in_flight,
            self.in_flight_expired,
            self.oldest_queued_age_seconds,
            self.dispatch_latency_seconds_max,
            self.dispatch_latency_seconds_mean,
            self.delivered_window,
            self.retry_scheduled,
            self.retries_total,
            self.failed_total,
            self.reconciliation_required,
            self.receipts_unprocessed,
            self.installations_quarantined,
        )
        return dict(zip(METRIC_NAMES, values, strict=True))


def dispatch_metrics(
    db: Any,
    *,
    installation_id: UUID | None = None,
    policy: ExecutionPolicy = DEFAULT_POLICY,
    now: datetime | None = None,
    tenant_id: UUID = PLATFORM,
) -> DispatchMetrics:
    """Count and measure the outbound runtime. Nothing here is stored.

    `installation_id` narrows every delivery and receipt figure to one
    installation, so an operator can ask about the connector they are actually
    worried about instead of reading a fleet aggregate.

    Latency is computed in PYTHON from `created_at` and `delivered_at` rather
    than by a SQL date difference, because the date-difference function is
    spelled differently in every dialect and a metrics query is the last place
    to grow a backend branch. That is what `policy.metrics_sample_limit` bounds:
    the read stays portable, so it must stay finite.
    """
    from sqlalchemy import case, func, or_, select

    moment = now or datetime.now(UTC)
    window_start = moment - timedelta(seconds=policy.metrics_window_seconds)

    outbox, inbox = deliveries(tenant_id), receipts(tenant_id)
    installed = installations(tenant_id)

    def _scoped(query: Any, model: Any) -> Any:
        query = query.where(*_mine(model, tenant_id))
        if installation_id is not None and hasattr(model, "installation_id"):
            return query.where(model.installation_id == installation_id)
        return query

    def _count(model: Any, *where: Any) -> int:
        query = _scoped(select(func.count()).select_from(model).where(*where), model)
        return int(db.execute(query).scalar_one() or 0)

    queued_states = ("pending", "retryable")

    oldest = db.execute(
        _scoped(
            select(func.min(outbox.created_at)).where(
                outbox.state.in_((*queued_states, "in_flight"))
            ),
            outbox,
        )
    ).scalar_one_or_none()
    oldest_age = (
        max(0.0, (moment - _as_utc(oldest)).total_seconds())
        if oldest is not None
        else 0.0
    )

    # Two aggregates in one pass: total attempts, and how many rows were
    # attempted at all. Their difference is the retry count, and computing it
    # this way avoids both a per-row `GREATEST(attempt_count - 1, 0)` and an
    # aggregate `FILTER` clause — neither of which every supported backend
    # spells the same way, and a metrics query is the last place to grow a
    # dialect branch.
    attempts_total, attempted_rows = db.execute(
        _scoped(
            select(
                func.coalesce(func.sum(outbox.attempt_count), 0),
                func.coalesce(
                    func.sum(case((outbox.attempt_count >= 1, 1), else_=0)),
                    0,
                ),
            ).select_from(outbox),
            outbox,
        )
    ).one()

    delivered_rows = (
        db.execute(
            _scoped(
                select(outbox.created_at, outbox.delivered_at)
                .where(
                    outbox.state == "delivered",
                    outbox.delivered_at.is_not(None),
                    outbox.delivered_at >= window_start,
                )
                .order_by(outbox.delivered_at.desc())
                .limit(policy.metrics_sample_limit),
                outbox,
            )
        )
    ).all()
    latencies = [
        max(0.0, (_as_utc(delivered) - _as_utc(created)).total_seconds())
        for created, delivered in delivered_rows
        if created is not None and delivered is not None
    ]

    quarantined = int(
        db.execute(
            select(func.count())
            .select_from(installed)
            .where(
                installed.state == "quarantined",
                *_mine(installed, tenant_id),
                *(
                    (installed.id == installation_id,)
                    if installation_id is not None
                    else ()
                ),
            )
        ).scalar_one()
        or 0
    )

    return DispatchMetrics(
        queue_depth=_count(outbox, outbox.state.in_(queued_states)),
        in_flight=_count(
            outbox,
            outbox.state == "in_flight",
            outbox.leased_until.is_not(None),
            outbox.leased_until >= moment,
        ),
        in_flight_expired=_count(
            outbox,
            outbox.state == "in_flight",
            or_(
                outbox.leased_until.is_(None),
                outbox.leased_until < moment,
            ),
        ),
        oldest_queued_age_seconds=oldest_age,
        dispatch_latency_seconds_max=max(latencies) if latencies else 0.0,
        dispatch_latency_seconds_mean=(
            sum(latencies) / len(latencies) if latencies else 0.0
        ),
        delivered_window=len(latencies),
        retry_scheduled=_count(outbox, outbox.state == "retryable"),
        retries_total=max(0, int(attempts_total or 0) - int(attempted_rows or 0)),
        failed_total=_count(outbox, outbox.state == "dead_letter"),
        reconciliation_required=_count(
            outbox, outbox.state == "reconciliation_required"
        ),
        receipts_unprocessed=_count(inbox, inbox.state.in_(("verified", "processing"))),
        installations_quarantined=quarantined,
    )


# ── Repair commands ─────────────────────────────────────────────────────────

#: A delivery may only be replayed out of these. `delivered` is excluded on
#: purpose: replaying a success is how a provider gets charged twice.
_REPLAYABLE_DELIVERY_STATES = frozenset(
    {"dead_letter", "reconciliation_required", "retryable"}
)
_REPLAYABLE_RECEIPT_STATES = frozenset({"dead_letter", "retryable"})


def replay_delivery(
    db: Any,
    delivery: Delivery,
    *,
    actor_admin_id: UUID | None = None,
    reason: str,
    acknowledge_possible_duplicate: bool = False,
) -> Delivery:
    """Return a stuck delivery to the queue, with its budget reset.

    `reason` is required. A repair with no stated reason is indistinguishable
    from a mistake when someone reads the trail six months later.

    A `reconciliation_required` row may have already reached the provider; it
    is requeued only when the operator passes
    ``acknowledge_possible_duplicate=True``, which the audit record preserves.
    """
    # Lock the FULL row first, then decide everything from the locked values. A
    # concurrent claim (state -> in_flight) or retention purge (payload ->
    # tombstone) cannot slip between the checks below and the write: replaying a
    # live in_flight row would overwrite a lease and send the message twice.
    # Pending edits are flushed first so the refresh does not discard them.
    from dotmac_integration.retention import is_delivery_redacted

    tenant_id = scope_of(delivery)
    db.flush()
    db.refresh(delivery, with_for_update=True)
    if is_delivery_redacted(delivery):
        raise NotRepairable(
            "delivery payload was redacted by retention; a tombstone is not a "
            "payload and must not be sent"
        )
    if delivery.error_code == "not_sent":
        raise NotRepairable("a person closed this as not sent")
    if owner_repeats(delivery.event_type):
        raise NotRepairable(OWNERS_TO_REPEAT)
    if delivery.state == "reconciliation_required" and not (
        acknowledge_possible_duplicate
    ):
        # EVERY ambiguous row, whatever its `error_code`: that field is
        # overwritten by an inconclusive reconcile, so it cannot carry the gate.
        raise NotRepairable(
            "this delivery's outcome is unknown, so it may already have reached "
            "the provider. Requeue it only with "
            "acknowledge_possible_duplicate=True, or reconcile it against "
            "provider evidence"
        )
    if delivery.state not in _REPLAYABLE_DELIVERY_STATES:
        raise NotRepairable(
            f"delivery is {delivery.state!r}; only "
            f"{sorted(_REPLAYABLE_DELIVERY_STATES)} may be replayed. Replaying "
            "a delivered effect is how a provider sees it twice"
        )
    previous_state, previous_attempts = delivery.state, delivery.attempt_count

    delivery.state = "pending"
    delivery.terminal_at = None  # live work again; the retention clock restarts
    # Reset, unlike the source. Leaving the count at the cap makes the replay a
    # no-op that looks like an action: the very next outcome dead-letters it.
    delivery.attempt_count = 0
    delivery.next_attempt_at = None
    if tenant_id != PLATFORM:
        cast(Any, delivery).first_failed_at = None
    delivery.leased_until = None
    delivery.error_code = None
    delivery.error_detail = None

    record_operation(
        db,
        action="delivery.replayed",
        entity_type="delivery_attempt",
        entity_id=str(delivery.id),
        actor_admin_id=actor_admin_id,
        tenant_id=tenant_id,
        details={
            "reason": reason,
            "previous_state": previous_state,
            # The evidence the reset would otherwise destroy.
            "previous_attempt_count": previous_attempts,
            "acknowledged_possible_duplicate": acknowledge_possible_duplicate,
        },
    )
    return delivery


def replay_receipt(
    db: Any,
    receipt: Receipt,
    *,
    actor_admin_id: UUID | None = None,
    reason: str,
) -> Receipt:
    """Return a stuck inbound receipt to `verified` for reprocessing."""
    if receipt.state not in _REPLAYABLE_RECEIPT_STATES:
        raise NotRepairable(
            f"receipt is {receipt.state!r}; only "
            f"{sorted(_REPLAYABLE_RECEIPT_STATES)} may be replayed"
        )
    tenant_id = scope_of(receipt)
    previous_state, previous_attempts = receipt.state, receipt.attempt_count

    # Preserve delivery_snapshot_json and every frozen identity field. Resetting
    # the retry budget neither unfreezes a dispatch nor proves legacy history fresh.
    receipt.state = "verified"
    receipt.attempt_count = 0
    if tenant_id != PLATFORM:
        cast(Any, receipt).first_failed_at = None
    receipt.error_code = None
    receipt.error_detail = None

    record_operation(
        db,
        action="receipt.replayed",
        entity_type="inbox_receipt",
        entity_id=str(receipt.id),
        actor_admin_id=actor_admin_id,
        tenant_id=tenant_id,
        details={
            "reason": reason,
            "previous_state": previous_state,
            "previous_attempt_count": previous_attempts,
        },
    )
    return receipt


def release_expired_leases(
    db: Any,
    *,
    now: datetime | None = None,
    actor_admin_id: UUID | None = None,
    tenant_id: UUID = PLATFORM,
) -> int:
    """Settle deliveries whose worker died. Returns the count.

    The outcome of such an attempt is UNKNOWN: the worker may have died after
    the provider accepted the request. A DELIVERY connector call is not
    idempotent by contract, so these rows go to `reconciliation_required` and
    are NEVER returned to the retry queue automatically (they were previously
    made `retryable`, which resent the effect after a crash). An operator may
    reconcile them against provider evidence or requeue explicitly with
    `replay_delivery(..., acknowledge_possible_duplicate=True)`.

    Idempotent and safe to run on a timer: it only touches rows whose lease has
    already expired, locks them `FOR UPDATE SKIP LOCKED`, and does not reset
    `attempt_count` — the attempt genuinely happened.
    """
    from dotmac_integration.execution import ambiguate_expired_delivery_leases

    moment = now or datetime.now(UTC)
    moved = ambiguate_expired_delivery_leases(
        db,
        now=moment,
        via="sweep",
        actor_admin_id=actor_admin_id,
        tenant_id=tenant_id,
    )
    return len(moved)
