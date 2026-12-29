"""The net under the needs: writes that take a needed thing away without a
command that would have asked. It lists only; nothing is refused.

At the end of the save it looks at a needed field that was emptied, a record
moved into statuses that need what it lacks, and a counted record removed,
moved or changed. Not seen: Core and ``text()`` statements. Not judged: what a
step nobody pressed writes (``follows``, and a report that asked an
``on_report`` step), reversals, and marked steps, which go on by design.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

from sqlalchemy.orm import Session, object_session

from dotmac_kernel import write_rules
from dotmac_kernel.commands import _press
from dotmac_kernel.conditions import text_of
from dotmac_kernel.doctype import kinds_by_table
from dotmac_kernel.needs import (
    Must,
    _judge,
    blank,
    company_needs,
    counted,
    has_company_needs,
    held_in,
    needs_of,
)
from dotmac_kernel.write_rules import CHANGE, DELETE, Write

_SKIP: Final = "dotmac_needs_net_skip"


def _unpressed(write: Write) -> str:
    """Remembers, as it is written, what the net does not judge. Never a reason."""
    press = _press.get()
    if press is None or write.target is None:
        return ""
    kind_code, code, _record = press.step
    excluded = (
        press.marked
        or press.reported
        or any(
            action.follows or action.reverses
            for declared, _ in list(kinds_by_table().values())
            if declared.code == kind_code
            for action in declared.record_actions
            if action.code == code
        )
    )
    if excluded and (session := object_session(write.target)) is not None:
        session.info.setdefault(_SKIP, set()).add(id(write.target))
    return ""


def _reader(session: Session, tenant_id: UUID) -> Any:
    return SimpleNamespace(
        db=session,
        tenant_id=tenant_id,
        actor_id=str(UUID(int=0)),
        audience="system",
        can=lambda _right: True,
    )


def _status(declared: Any, row: Any) -> str:
    life = declared.lifecycle
    return text_of(row.get(life.column)) if life.actions else ""


def _own(write: Write, declared: Any, model: type, need: Must, reader: Any) -> str:
    """What this write takes from its own record."""
    target, was = write.target, write.row or {}
    life = declared.lifecycle
    moved = bool(life.actions) and life.column in write.columns
    status = text_of(getattr(target, life.column)) if life.actions else ""
    held = held_in(life, need) if need.at else frozenset()
    if need.at and status not in held:
        return ""
    entered = bool(need.at) and moved and _status(declared, was) not in held
    emptied = [
        name
        for name in need.names
        if name in write.columns and name in was and not blank(was[name])
    ]
    broken = need.pair and any(
        name in write.columns and blank(was.get(name)) != blank(getattr(target, name))
        for name in need.names
    )
    if not (entered or broken or (emptied and not need.counts)):
        return ""
    said = _judge(reader, model, target, need, "", {})
    if not said:
        return ""
    what = (" and " if need.pair else " or ").join(said[0].labels)
    return f"moved to {status} without {what}" if entered else f"needed {what} emptied"


def _counted_away(
    write: Write, company: Any, reader: Any, session: Session
) -> Iterator[str]:
    """What this write takes from a record that counts it."""
    if write.operation not in (CHANGE, DELETE):
        return
    was = write.row or {}
    for declared, model in list(kinds_by_table().values()):
        for need, _source in needs_of(declared, company):
            if not need.counts:
                continue
            kind_code, column = counted(need.names[0])
            found = next(
                (k for k in kinds_by_table().values() if k[0].code == kind_code), None
            )
            if found is None or found[1].__table__ is not write.table:  # type: ignore[attr-defined]
                continue
            link = column or found[0].parent
            about = {link, *(name for name, _, _ in need.having)}
            if write.operation == CHANGE and not about & write.columns:
                continue
            old = was.get(link) or getattr(write.target, link, None)
            parent: Any = None if old is None else session.get(model, old)
            if parent is None or parent.tenant_id != reader.tenant_id:
                continue
            life = declared.lifecycle
            if text_of(getattr(parent, life.column)) not in held_in(life, need):
                continue
            for one in _judge(reader, model, parent, need, "", {}):
                yield f"left {declared.name.lower()} short: {one.sentence}"


def _at_end(session: Session, writes: Sequence[Write]) -> list[tuple[Write, str]]:
    skip = session.info.pop(_SKIP, set())
    kinds = {
        model.__table__: (kind, model) for kind, model in kinds_by_table().values()
    }  # type: ignore[attr-defined]
    found: list[tuple[Write, str]] = []
    company_of: dict[UUID, Any] = {}
    for write in writes:
        target: Any = write.target
        tenant_id = None if target is None else getattr(target, "tenant_id", None)
        if tenant_id is None or id(target) in skip:
            continue
        reader = _reader(session, tenant_id)
        if tenant_id not in company_of:
            company_of[tenant_id] = company_needs(reader)
        company = company_of[tenant_id]
        if write.operation == CHANGE and write.table in kinds:
            declared, model = kinds[write.table]
            for need, _source in needs_of(declared, company):
                if reason := _own(write, declared, model, need, reader):
                    found.append((write, reason))
        found += [(write, r) for r in _counted_away(write, company, reader, session)]
    return found


def install_net() -> None:
    """At start, and only where a need is declared or a company may add one:
    without either nothing is looked at."""
    declared_one = any(d.must for d, _ in list(kinds_by_table().values()))
    if not (declared_one or has_company_needs()):
        return
    if _unpressed not in write_rules.CHECKS:
        write_rules.CHECKS.append(_unpressed)
    if _at_end not in write_rules.AT_END:
        write_rules.AT_END.append(_at_end)


__all__ = ["install_net"]
