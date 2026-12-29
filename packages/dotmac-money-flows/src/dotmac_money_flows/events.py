"""Outbox event types emitted by money flows (payloads carry references only)."""

from __future__ import annotations

SETTLE_SETTLED_EVENT_TYPE = "money_flows.settle.settled.v1"
SETTLE_ATTENTION_EVENT_TYPE = "money_flows.settle.attention.v1"
FUNDED_CHARGE_DISCHARGED_EVENT_TYPE = "money_flows.funded_charge.discharged.v1"
FUNDED_CHARGE_ATTENTION_EVENT_TYPE = "money_flows.funded_charge.attention.v1"
#: What money-flows says about a service's prepaid charge, in the save itself.
SERVICE_UNPAID = "money_flows.service_unpaid"
SERVICE_PAID = "money_flows.service_paid"
#: Notice that a service stops on a day: ``(db, tenant_id, service_ref,
#: stops_on, now)``. Given only after stops were switched on again.
STOP_PLANNED = "money_flows.stop_planned"
#: For administrators, once, when the notices begin: ``(db, tenant_id, count,
#: since, stops_on, now)``.
STOPS_RESUMING = "money_flows.stops_resuming"
#: The refs-only observation the assembly turns into a Service Access Policy
#: ``RecordAccessInputV2`` (signal PREPAID_DEPLETED). Sent by ``service_stops_link``.
FUNDED_CHARGE_ACCESS_EVENT_TYPE = "money_flows.funded_charge.access.v1"
#: Continuation of a capped re-evaluation; the assembly routes it back to
#: ``on_settlement_settled``.
FUNDED_CHARGE_REEVALUATE_EVENT_TYPE = "money_flows.funded_charge.reevaluate.v1"
#: Continuation of a capped per-account terms re-check; the assembly routes it
#: back to ``reevaluate_account_terms``.
FUNDED_CHARGE_TERMS_RECHECK_EVENT_TYPE = "money_flows.funded_charge.terms_recheck.v1"

#: Continuation of a capped account-credit re-check; the assembly routes it back
#: to ``on_account_credit_changed``.
FUNDED_CHARGE_CREDIT_RECHECK_EVENT_TYPE = "money_flows.funded_charge.credit_recheck.v1"

EVENT_TYPES = (
    SETTLE_SETTLED_EVENT_TYPE,
    SETTLE_ATTENTION_EVENT_TYPE,
    FUNDED_CHARGE_DISCHARGED_EVENT_TYPE,
    FUNDED_CHARGE_ATTENTION_EVENT_TYPE,
    FUNDED_CHARGE_ACCESS_EVENT_TYPE,
    FUNDED_CHARGE_REEVALUATE_EVENT_TYPE,
    FUNDED_CHARGE_TERMS_RECHECK_EVENT_TYPE,
    FUNDED_CHARGE_CREDIT_RECHECK_EVENT_TYPE,
)

__all__ = [
    "EVENT_TYPES",
    "FUNDED_CHARGE_ACCESS_EVENT_TYPE",
    "FUNDED_CHARGE_ATTENTION_EVENT_TYPE",
    "FUNDED_CHARGE_CREDIT_RECHECK_EVENT_TYPE",
    "FUNDED_CHARGE_DISCHARGED_EVENT_TYPE",
    "FUNDED_CHARGE_REEVALUATE_EVENT_TYPE",
    "FUNDED_CHARGE_TERMS_RECHECK_EVENT_TYPE",
    "SETTLE_ATTENTION_EVENT_TYPE",
    "SETTLE_SETTLED_EVENT_TYPE",
]
