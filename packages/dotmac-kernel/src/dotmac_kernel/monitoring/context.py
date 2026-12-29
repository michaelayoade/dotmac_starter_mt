"""Who and what a log line belongs to: request, correlation, tenant, actor.

Requests get theirs from `dotmac_kernel.request_evidence`. Jobs and events bind
their own with `bind_context`, which always clears on the way out.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from dotmac_kernel.logging import request_id_var
from dotmac_kernel.request_evidence import (
    ANONYMOUS_KIND,
    UNSET_EVIDENCE,
    current_evidence,
    valid_request_id,
)

_bound: ContextVar[dict[str, str]] = ContextVar("dotmac_monitoring_context")


@contextmanager
def bind_context(
    *,
    request_id: str | None = None,
    correlation_id: str | None = None,
    tenant_id: str | None = None,
    actor_kind: str | None = None,
    actor_id: str | None = None,
    task_id: str | None = None,
    task_name: str | None = None,
    event_id: str | None = None,
    event_type: str | None = None,
) -> Iterator[None]:
    """Attach values to every log line until the block ends.

    A request or correlation id that is not a plain short id is ignored.
    """
    values = dict(_bound.get({}))
    for key, value in (
        ("request_id", valid_request_id(request_id)),
        ("correlation_id", valid_request_id(correlation_id)),
        ("tenant_id", tenant_id),
        ("actor_kind", actor_kind),
        ("actor_id", actor_id),
        ("task_id", task_id),
        ("task_name", task_name),
        ("event_id", event_id),
        ("event_type", event_type),
    ):
        if value:
            values[key] = str(value)
    token = _bound.set(values)
    try:
        yield
    finally:
        _bound.reset(token)


def current_context() -> dict[str, str]:
    """The values in force now. Absent values are left out."""
    values: dict[str, str] = {}
    request_id = request_id_var.get()
    if request_id:
        values["request_id"] = request_id
    evidence = current_evidence()
    if evidence is not UNSET_EVIDENCE and evidence.actor.kind != ANONYMOUS_KIND:
        values["actor_kind"] = evidence.actor.kind
        if evidence.actor.id:
            values["actor_id"] = evidence.actor.id
    values.update(_bound.get({}))
    return values


__all__ = [
    "bind_context",
    "current_context",
]
