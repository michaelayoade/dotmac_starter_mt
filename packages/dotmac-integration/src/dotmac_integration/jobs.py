"""The module's platform jobs, run by the platform job runner."""

from __future__ import annotations

from typing import Any

from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.settings_resolver import resolve

from dotmac_integration.brought import clear_expired
from dotmac_integration.checks import (
    check_everything,
    expire_waiting,
    forget_identifiers,
)
from dotmac_integration.connector_source import connector_registry
from dotmac_integration.copying import compare_due
from dotmac_integration.differences import ask_where_differs
from dotmac_integration.error_address import publish as publish_error_address
from dotmac_integration.held_calls import HeldRun, process_held_calls
from dotmac_integration.messages import erase_old
from dotmac_integration.outside import KEEP_DAYS, clear_old
from dotmac_integration.received_clearing import clear_old_events, erase_received
from dotmac_integration.record_telling import tell_waiting
from dotmac_integration.silent_reads import tell_silent


def clear_held_calls(sessions: Any, scope: object, context: object) -> JobOutcome:
    """Check, apply or expire the platform's held calls. A job of mode
    ``own_session``: ``sessions.transaction`` is the unit of work, so each call
    is committed by itself and a repeat after a crash records nothing twice."""
    return _outcome(
        process_held_calls(sessions.transaction, registry=connector_registry())
    )


def clear_organisation_held_calls(
    sessions: Any, scope: object, context: Any
) -> JobOutcome:
    """The same for one organisation, whose sessions the runner binds to it."""
    if context.tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        expire_waiting(db, context.tenant_id)
    with sessions.transaction() as db:
        forget_identifiers(db, context.tenant_id)
    with sessions.transaction() as db:
        check_everything(db, context.tenant_id)
    with sessions.transaction() as db:
        erase_old(db, context.tenant_id)
    with sessions.transaction() as db:
        erase_received(db, context.tenant_id)
    with sessions.transaction() as db:
        clear_old_events(db, context.tenant_id)
    with sessions.transaction() as db:
        clear_old(db, context.tenant_id)
    with sessions.transaction() as db:
        clear_expired(db, context.tenant_id)
    with sessions.transaction() as db:
        compare_due(db, context.tenant_id)
    with sessions.transaction() as db:
        ask_where_differs(db, context.tenant_id)
    with sessions.transaction() as db:
        publish_error_address(db, context.tenant_id)
    with sessions.transaction() as db:
        kept = resolve(db, KEEP_DAYS, tenant_id=context.tenant_id)
        tell_waiting(db, context.tenant_id, kept)
    outcome = _outcome(
        process_held_calls(
            sessions.transaction,
            registry=connector_registry(),
            tenant_id=context.tenant_id,
        )
    )
    with sessions.transaction() as db:
        tell_silent(db, context.tenant_id)
    return outcome


def _outcome(run: HeldRun) -> JobOutcome:
    counters = {
        "accepted": run.accepted,
        "rejected": run.rejected,
        "expired": run.expired,
        "kept": run.kept,
        "crashed": run.crashed,
    }
    return JobOutcome(
        detail=", ".join(f"{name} {count}" for name, count in counters.items()),
        counters=counters,
    )
