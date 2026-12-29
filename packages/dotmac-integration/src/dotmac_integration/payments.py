"""A payment provider's notice, read the same way whichever provider sent it.

A notice is a fact that came in. Nothing here books it: the module that owns the
money declares a :class:`~.flows.CallbackSpec` with ``connector_key=""``, reads
the notice with :func:`payment_notice`, and books through its own money command
in its own task, keyed by :attr:`PaymentNotice.key` so that one notice books
once. A notice names what the provider says; what was expected, and whether the
two agree, is that module's to judge.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.app_keys import outside_paused
from dotmac_kernel.record_actions import install_outside_addresses

from dotmac_integration.payment_state import (
    FAILED,
    PAID,
    UNDER_WAY,
    UNKNOWN,
    state_of,
)

#: ``observation_kind`` of a connector -> what happened.
_KINDS: Final = {
    "capture": "payment",
    "capture_failed": "payment_failed",
    "capture_pending": "payment_pending",
    "refund": "refund",
    "refund_failed": "refund_failed",
    "dispute": "dispute",
    "dispute_ended": "dispute_ended",
}
_CURRENCY: Final = re.compile(r"[A-Z]{3}")


@dataclass(frozen=True, slots=True)
class PaymentNotice:
    #: "payment", "payment_failed", "payment_pending", "refund",
    #: "refund_failed", "dispute" or "dispute_ended".
    kind: str
    #: The provider says the money moved.
    settled: bool
    amount: Decimal
    currency: str
    #: Our reference, as the provider returns it; "" if it returned none.
    reference: str
    #: The connection and the provider's event: one notice, once.
    key: str
    #: The payment's state (``payment_state``): "under_way", "paid", "failed",
    #: or "" for a refund or a word not known.
    state: str = ""
    #: The connection and our reference: one payment, whatever is said of it.
    payment: str = ""


def payment_notice(record: Any) -> PaymentNotice | None:
    """The notice a received record carries, or None if it is not one: an
    unreadable amount or an unknown kind is never guessed."""
    payload = record.payload
    kind = _KINDS.get(str(payload.get("observation_kind")))
    money = payload.get("amount")
    if kind is None or not isinstance(money, dict):
        return None
    currency = money.get("currency")
    written = money.get("amount")
    if not isinstance(currency, str) or _CURRENCY.fullmatch(currency) is None:
        return None
    if not isinstance(written, str):
        return None
    try:
        amount = Decimal(written)
    except InvalidOperation:
        return None
    if not amount.is_finite() or amount <= 0:
        return None
    reference = payload.get("merchant_reference")
    reference = reference if isinstance(reference, str) else ""
    said = state_of(payload.get("provider_status"))
    state = {
        "payment": said,
        "payment_failed": FAILED,
        "payment_pending": UNDER_WAY,
    }.get(kind, "")
    if kind == "payment_pending" and not reference:
        return None  # no payment of ours it could be a state of
    return PaymentNotice(
        kind=kind,
        settled=kind in ("payment", "refund") and said == PAID,
        amount=amount,
        currency=currency,
        reference=reference,
        key=f"{record.installation_id}:{record.provider_event_id}",
        state=state,
        payment=f"{record.installation_id}:{reference}" if reference and state else "",
    )


PAYMENT_EVENT: Final = "integration.payment.v1"


class PaymentRefused(ValueError):
    """Carries a sentence for the person."""


def start_payment(
    db: Any,
    *,
    tenant_id: UUID,
    capability_id: str,
    reference: str,
    amount: Decimal,
    currency: str,
    minor_units: int = 2,
    payer_contact: str = "",
    return_url: str = "",
) -> UUID:
    """Ask the chosen provider to take a payment from a payer; the id to follow.

    Books nothing: the payer has not paid. The money arrives as a notice, whose
    ``reference`` is this one. The same reference is started once. The caller
    decides who may start a payment.
    """
    from dotmac_integration import checks
    from dotmac_integration.execution import enqueue_delivery
    from dotmac_integration.tasks import queue_delivery

    if not reference.strip() or amount <= 0 or not amount.is_finite():
        raise PaymentRefused("A payment needs a reference and an amount above zero")
    serving = checks._serving(db, tenant_id, capability_id)
    if serving is None:
        raise PaymentRefused("No provider is chosen for payments")
    connection, binding = serving
    command: dict[str, object] = {
        "intent_reference": reference.strip(),
        "amount": format(amount, "f"),
        "currency": currency,
        "currency_minor_units": minor_units,
    }
    if payer_contact:
        command["payer_contact"] = payer_contact
    if return_url:
        command["return_url"] = return_url
    delivery, new = enqueue_delivery(
        db,
        installation_id=connection.id,
        capability_binding_id=binding.id,
        event_type=PAYMENT_EVENT,
        idempotency_key=f"payment:{reference.strip()}",
        payload=command,
        tenant_id=tenant_id,
    )
    if new:
        queue_delivery(db, tenant_id=tenant_id, delivery_id=delivery.id)
    return delivery.id


def payment_started(db: Any, *, tenant_id: UUID, delivery_id: UUID) -> dict[str, str]:
    """``state`` is "waiting", "ready", "failed" or "unknown" (sent, and the
    provider may have it: nothing is asked again); ``checkout_url`` is where the
    payer pays, if the provider gave one."""
    from dotmac_integration.planes import deliveries

    delivery = db.get(deliveries(tenant_id), delivery_id)
    if (
        delivery is None
        or delivery.tenant_id != tenant_id
        or delivery.event_type != PAYMENT_EVENT
    ):
        raise LookupError("no such payment")
    if delivery.state == "delivered" and outside_paused(db):
        # a page made before a restore isn't opened again while paused
        return {"state": "waiting", "checkout_url": ""}
    if delivery.state == "delivered":
        url = (delivery.result_json or {}).get("checkout_url")
        return {"state": "ready", "checkout_url": str(url or "")}
    return {"state": _unfinished(delivery.state), "checkout_url": ""}


def _unfinished(state: str) -> str:
    """ "failed" only where it is certain that nothing was done."""
    if state == "reconciliation_required":
        return UNKNOWN
    return FAILED if state == "dead_letter" else "waiting"


def payment_unknown(db: Any, *, tenant_id: UUID, reference: str) -> bool:
    """Was the start of this payment sent without an answer we can read?"""
    from dotmac_integration.planes import deliveries

    held = deliveries(tenant_id)
    return (
        db.scalar(
            sa.select(held.id)
            .where(
                held.tenant_id == tenant_id,
                held.event_type == PAYMENT_EVENT,
                held.idempotency_key == f"payment:{reference}",
                held.state == "reconciliation_required",
            )
            .limit(1)
        )
        is not None
    )


#: What a payment reference has come to: one capability for every provider.
#: Its answer says ``state`` in ``payment_state``'s words; no provider's own
#: code is read outside its connector.
REFERENCE_STATUS: Final = "payments.reference.status.v1"


@dataclass(frozen=True, slots=True)
class PaymentConnection:
    """The connection that would start a payment now."""

    connection_id: UUID
    provider: str
    #: Live money or test money, as entered with it; None: not said.
    live: bool | None
    #: It can also be asked what a reference came to.
    can_ask: bool
    #: Which account it speaks for now (``connections.account_mark``).
    mark: str | None = None


@dataclass(frozen=True, slots=True)
class ReferenceAnswer:
    """What the provider itself says of a reference, asked by us."""

    paid: bool
    amount: Decimal
    currency: str
    reference: str
    live: bool | None
    paid_at: datetime | None
    #: ``payment_state``: "under_way", "paid", "failed", or "" for a word not
    #: known. Money that is under way is not paid.
    state: str = ""
    #: The provider's own calendar day of the money.
    paid_on: date | None = None
    #: The provider's own reference of the payment itself.
    provider_reference: str = ""


class ProviderNotAnswering(RuntimeError):
    """The provider could not be asked now; ask again later."""


def _provider_of(connector_key: str) -> str:
    return connector_key.removesuffix("_checkout").upper()


def _asking_binding(db: Any, tenant_id: UUID, connection_id: UUID) -> Any:
    from dotmac_integration.planes import bindings

    bound = bindings(tenant_id)
    return db.execute(
        sa.select(bound.id).where(
            bound.tenant_id == tenant_id,
            bound.installation_id == connection_id,
            bound.capability_id == REFERENCE_STATUS,
            bound.state == "enabled",
        )
    ).scalar()


def connection_on(db: Any, *, tenant_id: UUID, connection_id: UUID) -> bool:
    """Whether a question to this connection can be answered at all now."""
    from dotmac_integration.planes import installations

    row = db.get(installations(tenant_id), connection_id)
    return (
        row is not None
        and row.tenant_id == tenant_id
        and row.state == "enabled"
        and _asking_binding(db, tenant_id, connection_id) is not None
    )


def _mode(db: Any, tenant_id: UUID, connection: Any) -> bool | None:
    from dotmac_integration.planes import revisions

    revision = (
        db.get(revisions(tenant_id), connection.current_config_revision_id)
        if connection.current_config_revision_id
        else None
    )
    config = (revision.config_json if revision else {}) or {}
    # each connector's form has its own required field for this
    said = config.get("mode") or config.get("environment")
    return {"live": True, "test": False, "demo": False, "sandbox": False}.get(str(said))


def payment_connection(
    db: Any, *, tenant_id: UUID, capability_id: str
) -> PaymentConnection | None:
    """The connection chosen for a capability, or None."""
    from dotmac_integration import checks

    serving = checks._serving(db, tenant_id, capability_id)
    if serving is None:
        return None
    connection = serving[0]
    return PaymentConnection(
        connection.id,
        _provider_of(str(connection.connector_key)),
        _mode(db, tenant_id, connection),
        _asking_binding(db, tenant_id, connection.id) is not None,
        account_mark(db, tenant_id=tenant_id, connection_id=connection.id),
    )


#: Through these money is taken, and told of.
_TAKES: Final = "payments.intent.v1"
_TELLS: Final = "payments.settlement.observation.v1"


def payment_connections(
    db: Any, *, tenant_id: UUID
) -> list[tuple[UUID, str, bool, str]]:
    """(id, provider, takes payments, name and kind) of every connection, not
    retired, through which a provider's money is taken or told of."""
    from dotmac_integration.planes import bindings, installations

    connected, bound = installations(tenant_id), bindings(tenant_id)
    found: dict[UUID, tuple[str, bool, str]] = {}
    for row_id, key, name, capability in db.execute(
        sa.select(
            connected.id,
            connected.connector_key,
            connected.name,
            bound.capability_id,
        )
        .join(bound, bound.installation_id == connected.id)
        .where(
            connected.tenant_id == tenant_id,
            connected.state != "retired",
            bound.capability_id.in_((_TAKES, _TELLS)),
        )
    ).all():
        takes = found.get(row_id, ("", False, ""))[1] or capability == _TAKES
        found[row_id] = (_provider_of(str(key)), takes, f"{name} ({key})")
    return [(row_id, *said) for row_id, said in found.items()]


def account_mark(db: Any, *, tenant_id: UUID, connection_id: UUID) -> str | None:
    """Which account a connection speaks for now. A provider's "not there"
    counts only from the account a payment was asked of."""
    from dotmac_integration import connections

    return connections.account_mark(db, tenant_id, connection_id)


def reference_connection(
    db: Any, *, tenant_id: UUID
) -> tuple[UUID, bool | None] | None:
    """The connection that would ask for a payment reference now: its id, and
    whether it is live (True), a demo (False) or doesn't say. None: none is
    chosen. Nothing else of its settings goes out."""
    from dotmac_integration import checks

    serving = checks._serving(db, tenant_id, REFERENCE_CAPABILITY)
    if serving is None:
        return None
    return serving[0].id, _mode(db, tenant_id, serving[0])


def status_connection(db: Any, *, tenant_id: UUID) -> UUID | None:
    """The connection chosen to say what a payment reference came to, while
    it is on. A provider may have another connection for that than the one that
    gave the reference."""
    from dotmac_integration import checks

    serving = checks._serving(db, tenant_id, REFERENCE_STATUS)
    return None if serving is None else serving[0].id


def account_named(db: Any, *, tenant_id: UUID, connection_id: UUID) -> str:
    """The account a connection says it is for, where its form has one (a
    merchant's number); "" where the provider names it by the key alone."""
    from dotmac_integration.planes import installations, revisions

    row = db.get(installations(tenant_id), connection_id)
    if row is None or row.tenant_id != tenant_id:
        return ""
    revision = (
        db.get(revisions(tenant_id), row.current_config_revision_id)
        if row.current_config_revision_id
        else None
    )
    config = (revision.config_json if revision else {}) or {}
    return str(config.get("merchant_id") or "")


def connection_facts(
    db: Any, *, tenant_id: UUID, connection_id: UUID
) -> tuple[str, bool | None]:
    """(provider, live or test) of one connection; ("", None) if it is gone."""
    from dotmac_integration.planes import installations

    row = db.get(installations(tenant_id), connection_id)
    if row is None or row.tenant_id != tenant_id:
        return "", None
    return _provider_of(str(row.connector_key)), _mode(db, tenant_id, row)


def ask_reference(
    sessions: Any, tenant_id: UUID, reference: str, *, connection_id: UUID
) -> ReferenceAnswer | None:
    """Ask one connection what one of our references came to. None: it does not
    know it. For a task: nothing is held open while the provider answers."""
    from dotmac_integration.connector_source import connector_registry
    from dotmac_integration.query_contract import (
        QueryInvocationError,
        QueryPreparationError,
        execute_prepared_query,
        prepare_query,
    )
    from dotmac_integration.spi import QueryStatus
    from dotmac_integration.tasks import capability_registry

    registry = connector_registry()
    try:
        with sessions.transaction() as db:
            binding = _asking_binding(db, tenant_id, connection_id)
            if binding is None:
                raise ProviderNotAnswering("this connection cannot be asked")
            prepared = prepare_query(
                db,
                binding,
                {"number": reference},
                registry=registry,
                capability_registry=capability_registry(),
                tenant_id=tenant_id,
            )
        result = execute_prepared_query(
            prepared,
            registry=registry,
            capability_registry=capability_registry(),
        )
    except (QueryPreparationError, QueryInvocationError, LookupError) as error:
        raise ProviderNotAnswering(type(error).__name__) from None
    if result.status is QueryStatus.NOT_FOUND:
        return None
    if result.status is not QueryStatus.SUCCEEDED or result.observation is None:
        raise ProviderNotAnswering(result.status.value)
    return read_answer(result.observation)


def read_answer(said: Any) -> ReferenceAnswer:
    """An answer as it is used: what is missing or unreadable is never guessed."""
    try:
        amount = Decimal(str(said["amount"]))
    except (KeyError, InvalidOperation):
        amount = Decimal(0)
    try:
        paid_at = datetime.fromisoformat(str(said.get("paid_at") or ""))
    except ValueError:
        paid_at = None
    if paid_at is not None and paid_at.tzinfo is None:
        paid_at = None
    live = said.get("live")
    state = str(said.get("state", ""))
    state = state if state in (PAID, UNDER_WAY, FAILED) else ""
    try:
        paid_on = date.fromisoformat(str(said.get("paid_on") or ""))
    except ValueError:
        paid_on = None
    return ReferenceAnswer(
        state == PAID and amount.is_finite() and amount > 0,
        amount,
        str(said.get("currency", "")),
        str(said.get("reference", "")),
        live if isinstance(live, bool) else None,
        paid_at,
        state,
        paid_on,
        str(said.get("provider_reference") or ""),
    )


REFERENCE_CAPABILITY: Final = "payments.reference.issuance.v1"
REFERENCE_EVENT: Final = "integration.payment_reference.v1"


def request_reference(
    db: Any,
    *,
    tenant_id: UUID,
    order_id: str,
    amount: Decimal,
    currency: str,
    minor_units: int,
    service_type_id: str,
    payer_name: str,
    payer_email: str,
    payer_phone: str = "",
    description: str = "",
) -> UUID:
    """Ask the chosen provider for a payment reference; the id to follow. The
    same order is asked once. The caller decides who may ask."""
    from dotmac_integration import checks
    from dotmac_integration.execution import enqueue_delivery
    from dotmac_integration.tasks import queue_delivery

    serving = checks._serving(db, tenant_id, REFERENCE_CAPABILITY)
    if serving is None:
        raise PaymentRefused("No provider is chosen for payment references")
    connection, binding = serving
    if _mode(db, tenant_id, connection) is None:
        raise PaymentRefused("The connection doesn't say whether it is live or demo")
    command: dict[str, object] = {
        "order_id": order_id,
        "amount": format(amount, "f"),
        "currency": currency,
        "currency_minor_units": minor_units,
        "service_type_id": service_type_id,
        "payer_name": payer_name,
        "payer_email": payer_email,
    }
    if payer_phone:
        command["payer_phone"] = payer_phone
    if description:
        command["description"] = description
    delivery, new = enqueue_delivery(
        db,
        installation_id=connection.id,
        capability_binding_id=binding.id,
        event_type=REFERENCE_EVENT,
        idempotency_key=f"reference:{order_id}",
        payload=command,
        tenant_id=tenant_id,
    )
    if new:
        queue_delivery(db, tenant_id=tenant_id, delivery_id=delivery.id)
    return delivery.id


def reference_issued(db: Any, *, tenant_id: UUID, delivery_id: UUID) -> tuple[str, str]:
    """("waiting" | "ready" | "failed" | "unknown", the reference or "")."""
    from dotmac_integration.planes import deliveries

    delivery = db.get(deliveries(tenant_id), delivery_id)
    if (
        delivery is None
        or delivery.tenant_id != tenant_id
        or delivery.event_type != REFERENCE_EVENT
    ):
        raise LookupError("no such request")
    number = delivery.provider_reference or ""
    if delivery.state == "delivered" and number:
        return "ready", number
    return _unfinished(delivery.state), number


#: Result fields in which a connector answers with a page for the person.
_ADDRESS_FIELDS: Final = ("checkout_url",)


def address_given(
    db: Any, tenant_id: UUID, url: str, delivery_id: UUID | None = None
) -> str | None:
    """The name of the connection that answered with exactly this address."""
    from dotmac_integration.planes import deliveries, installations

    sent, connection = deliveries(tenant_id), installations(tenant_id)
    only = () if delivery_id is None else (sent.id == delivery_id,)
    for name in _ADDRESS_FIELDS:
        found = db.scalar(
            sa.select(connection.name)
            .join(sent, sent.installation_id == connection.id)
            .where(
                sent.tenant_id == tenant_id,
                connection.tenant_id == tenant_id,
                sent.state == "delivered",
                sent.result_json[name].as_string() == url,
                *only,
            )
            .limit(1)
        )
        if found is not None:
            return str(found)
    return None


install_outside_addresses(address_given)

__all__ = [
    "PAYMENT_EVENT",
    "PaymentConnection",
    "REFERENCE_CAPABILITY",
    "REFERENCE_EVENT",
    "REFERENCE_STATUS",
    "PaymentNotice",
    "PaymentRefused",
    "account_mark",
    "account_named",
    "address_given",
    "ProviderNotAnswering",
    "ReferenceAnswer",
    "ask_reference",
    "connection_facts",
    "payment_connections",
    "payment_connection",
    "reference_connection",
    "read_answer",
    "payment_notice",
    "payment_started",
    "payment_unknown",
    "reference_issued",
    "request_reference",
    "start_payment",
    "status_connection",
]
