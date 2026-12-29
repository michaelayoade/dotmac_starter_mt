"""A round ends when its record leaves it.

Whatever page, form, job or road changed a record, the open round that asked
about it is looked at again before the save ends: a record that went back, was
withdrawn or replaced has no round left standing in anybody's list. A vote is
compared all the same (`registry.decide`), so a change no save shows here (a
price list, a published text) can't be approved either.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from sqlalchemy import inspect, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from dotmac_approvals import processes, registry
from dotmac_approvals.models import ProcessRun
from dotmac_approvals.process_contracts import RunState

_LOG: Final = logging.getLogger(__name__)

#: The session's note of what this transaction changed.
TOUCHED: Final = "approvals.touched"
ENDED: Final = "The record went back, was withdrawn or was changed"


def noted(db: Session, context: Any = None) -> None:
    """After each flush: which subjects of which processes were written."""
    watched = [
        (code, model, column)
        for code, process in registry.registered_processes().items()
        for model, column in process.watched
    ]
    for row, gone in (
        *((row, False) for row in db.new),
        *((row, False) for row in db.dirty),
        *((row, True) for row in db.deleted),
    ):
        for code, model, column in watched:
            if not isinstance(row, model):
                continue
            # a deleted row can't be read again: only what it still holds
            held = inspect(row).dict
            tenant = held.get("tenant_id") if gone else getattr(row, "tenant_id", None)
            subject = held.get(column) if gone else getattr(row, column, None)
            if tenant is not None and subject is not None:
                db.info.setdefault(TOUCHED, set()).add((tenant, code, str(subject)))


def _read_again(db: Session, models: set[type]) -> None:
    """Values are compared as they are stored, not as they were typed (2 and
    2.000000 are one amount): the held rows are read back before anyone asks."""
    for row in list(db.identity_map.values()):
        if isinstance(row, tuple(models)):
            db.refresh(row)


def settle(db: Session) -> None:
    """Before the outermost save ends: end what its record no longer waits on.
    A savepoint's end is too early: a submit moves the record before it notes
    the new round."""
    if db.in_nested_transaction():
        return
    db.flush()  # the last changes are noted by this flush
    touched = db.info.pop(TOUCHED, None)
    if not touched:
        return
    registered = registry.registered_processes()
    found: list[tuple[Any, Any, ProcessRun]] = []
    asked: dict[tuple[Any, str], list[str]] = {}
    for tenant_id, code, subject_id in sorted(touched, key=str):
        asked.setdefault((tenant_id, code), []).append(subject_id)
    for (tenant_id, code), subjects in asked.items():
        process = registered.get(code)
        if process is None:
            continue
        open_runs = db.scalars(
            select(ProcessRun).where(
                ProcessRun.tenant_id == tenant_id,
                ProcessRun.process_code == code,
                ProcessRun.subject_id.in_(subjects),
                ProcessRun.state == RunState.OPEN,
            )
        ).all()
        found += [(tenant_id, process, run) for run in open_runs]
    if found:
        _read_again(db, {m for _, process, _ in found for m, _ in process.watched})
    for tenant_id, process, run in found:
        try:
            now = process.stands(db, tenant_id, run.subject_id, run.id)
        except SQLAlchemyError:
            raise
        except Exception as error:
            # what it waits with can't be worked out: the round stays, and a
            # vote on it is compared (and fails) there
            _LOG.warning("round %s kept: %s", run.id, type(error).__name__)
            continue
        changed = process.ends_on_change and now != run.content_digest
        if now is None or changed:
            processes.end_round(db, tenant_id=tenant_id, run_id=run.id, reason=ENDED)
