"""Billing's money is written by billing's own commands, never by this module.

Each command runs in the caller's save, rooted on the billing account this module
has already locked, so several of them follow one another and a refusal of any
undoes the whole. A command's key is made from what money-flows was asked, so a
repeat gives the same answers. Who acts is who is signed in, or the named job;
either needs the command's own right.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_billing import BillingPorts, billing_commands
from dotmac_kernel.audit_record import running_job, signed_in_person
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Answer, Key, run_command
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.lists import STAFF, ListContext
from sqlalchemy.orm import Session


def actor_of(db: Session) -> str:
    """Who is asking: the signed-in person, else the job that is running."""
    person: Any = signed_in_person(db)
    actor = None if person is None else str(person.id)
    actor = actor or running_job()
    if actor is None:
        raise ForbiddenError("Nobody is signed in and no job is named.")
    return str(actor)


def answer_billing(
    db: Session,
    scope: TenantScope,
    command: str,
    value: Any,
    *,
    key: str,
    at: datetime,
    ports: BillingPorts | None = None,
    right: str | None = None,
) -> Answer:
    """Run one billing command and give its answer.

    ``at`` is when the fact happened: this module reads no clock. ``right``: the
    right of the press this is a part of, asked of the person instead of the
    command's own; a job always needs the command's own."""
    person: Any = signed_in_person(db)
    actor = running_job() if person is None else str(person.id)
    if actor is None:
        raise ForbiddenError("Nobody is signed in and no job is named.")
    ctx = ListContext(
        db=db,
        tenant_id=scope.tenant_id,
        actor=person,
        actor_id=actor,
        now=at,
        audience=STAFF,
    )
    asked = billing_commands(ports or BillingPorts())[command]
    if right and person is not None:
        asked = replace(asked, permission=right)
    return run_command(ctx, asked, value, Key("message", key))


def run_billing(
    db: Session,
    scope: TenantScope,
    command: str,
    value: Any,
    *,
    key: str,
    at: datetime,
    ports: BillingPorts | None = None,
    right: str | None = None,
) -> UUID:
    """The same, giving the id of the record it answers about."""
    return answer_billing(
        db, scope, command, value, key=key, at=at, ports=ports, right=right
    ).record_id


__all__ = ["answer_billing", "run_billing"]
