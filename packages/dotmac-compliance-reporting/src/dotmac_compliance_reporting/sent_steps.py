"""The buttons of a sending, each by :mod:`sent`'s own function."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date
from typing import Any
from uuid import UUID

from dotmac_kernel.commands import DONE, Answer, Key
from dotmac_kernel.exceptions import NotFoundError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.record_actions import actions_of, carried_by

from dotmac_compliance_reporting import duty_file, sent
from dotmac_compliance_reporting.models import SentFile


def _row(ctx: ListContext, record_id: UUID) -> SentFile:
    row = ctx.db.get(SentFile, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise NotFoundError("There is no such sending.")
    return row


def _inside(
    work: Callable[[ListContext, SentFile, Mapping[str, Any]], None],
) -> Callable[..., Answer]:
    def run(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Key,
        reason: str = "",
        day: date | None = None,
        values: Mapping[str, Any] | None = None,
    ) -> Answer:
        row = _row(ctx, record_id)
        work(ctx, row, values or {})
        return Answer(DONE, row.id, ctx.actor_id, ctx.now, row.status)

    return run


def _on(values: Mapping[str, Any]) -> date | None:
    on = values.get("on_date")
    return date.fromisoformat(on) if isinstance(on, str) else on


def _send(ctx: ListContext, row: SentFile, values: Mapping[str, Any]) -> None:
    sent.send(ctx, row, sent_on=_on(values), sent_how=str(values.get("by_means") or ""))


def _said(
    work: Callable[[ListContext, SentFile, Mapping[str, Any]], None],
) -> Callable[[ListContext, SentFile, Mapping[str, Any]], None]:
    def run(ctx: ListContext, row: SentFile, values: Mapping[str, Any]) -> None:
        duty_file.may_be_said(ctx.db, ctx.tenant_id, row, ctx.now)
        work(ctx, row, values)

    return run


def wire(module: ModuleManifest) -> None:
    actions_of(SentFile, module=module)
    for code, work in (
        ("look", lambda ctx, row, values: sent.look(ctx, row)),
        ("back", lambda ctx, row, values: sent.back(row)),
        ("send", _send),
        (
            "confirm_sent",
            _said(lambda ctx, row, v: sent.said_it_went(ctx, row, sent_on=_on(v))),
        ),
        (
            "confirm_not_sent",
            _said(lambda ctx, row, v: sent.said_it_did_not_go(ctx, row)),
        ),
    ):
        carried_by(SentFile, code, _inside(work), inside=True)


__all__ = ["wire"]
