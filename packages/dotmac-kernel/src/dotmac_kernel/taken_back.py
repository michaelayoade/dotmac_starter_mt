"""How a record made by an import is taken back, said once by its owner.

The owner gives it to the record's resource (``taken_back=``). Nothing is
deleted: the record is switched off or closed by the owner's own command, and
only where nobody changed or used it since (which the importer judges). A money
record is taken back only while it is an untouched draft, and only where its
owner says what a draft is.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from dotmac_kernel.lists import ListContext


@dataclass(frozen=True, slots=True)
class TakenBack:
    #: What is done to a record, one word for a person: "Switched off".
    how: str
    #: The ordinary way to put right what can't be taken back.
    instead: str
    #: That this record is already ended.
    done: Callable[[Any], bool]
    #: ``(ctx, resource, record_id, key, reason)``, by the owner's own command,
    #: which asks its own right and may refuse in words. ``reason`` is what the
    #: person typed, for a step that asks why.
    back: Callable[[ListContext, Any, UUID, str, str], None]
    #: Why this record can't be taken back, in the owner's words, or "". Said
    #: in the preview and asked again by ``back``.
    stands: Callable[[ListContext, UUID], str] | None = None
    #: That the record is still a draft. A money record without it is never
    #: taken back.
    draft: Callable[[Any], bool] | None = None
    #: The declared action that ends it, whose right the preview asks too.
    step: str = ""


def ended_by_step(
    step: str,
    how: str,
    instead: str,
    *,
    done: Callable[[Any], bool],
    draft: Callable[[Any], bool],
    stands: Callable[[ListContext, UUID], str] | None = None,
) -> TakenBack:
    """For a document that ends by its own action (void, cancel): that action,
    with its right, its refusals and the reason the person typed."""

    def back(
        ctx: ListContext, item: Any, record_id: UUID, key: str, reason: str
    ) -> None:
        from dotmac_kernel.doctype_resource import send

        spec = item.kind.declared.spec
        version = spec.version.read(ctx, str(record_id)) if spec.version else None
        # the box is named apart where the record has a "why" of its own
        box = "why_now" if "why" in item.model.__table__.columns else "why"
        send(ctx, item, step, str(record_id), {box: reason}, version, key=key)

    return TakenBack(how, instead, done, back, stands, draft, step)


def switched_off(instead: str, flag: str = "active") -> TakenBack:
    """For a list that ends by its yes/no field: switched off, as on its page."""

    def done(row: Any) -> bool:
        return not getattr(row, flag)

    def back(
        ctx: ListContext, item: Any, record_id: UUID, key: str, reason: str
    ) -> None:
        from dotmac_kernel.doctype_resource import send

        spec = item.kind.declared.spec
        version = spec.version.read(ctx, str(record_id))
        if any(action.code == "switch_off" for action in spec.actions):
            send(ctx, item, "switch_off", str(record_id), {}, version, key=key)
        else:
            send(ctx, item, "change", str(record_id), {flag: ""}, version, key=key)

    return TakenBack("Switched off", instead, done, back)


__all__ = ["TakenBack", "ended_by_step", "switched_off"]
