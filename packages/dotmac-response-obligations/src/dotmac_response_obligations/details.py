"""Details and evidence of response obligations: each is seen through its
parent with the parent's rights, so that its links say who reads, writes and
sees. No list, page or export comes with it."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited, declaration_of
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Kept,
    Lifecycle,
    existing,
    kept,
    kind,
    link,
    removed_only,
)

from dotmac_response_obligations.models import (
    ResponseClockPause,
    ResponseObservation,
    ResponsePolicyStop,
    ResponseTarget,
)


def _part(
    model: type,
    code: str,
    name: str,
    read: str,
    change: str,
    title: str,
    column: str = "",
    parent: str = "",
    said: str = "",
    ends: str | Kept = "",
    made_by: tuple[str, ...] = (),
) -> None:
    """``column``: the key to the parent; without one, a record of its own."""
    # no change history: nothing was recorded before, and none is added here
    if declaration_of(model.__table__) is None:  # type: ignore[attr-defined]
        audited(record=False)(model)
    existing(
        model,
        kind(
            code,
            name,
            read=read,
            change=change,
            lifecycle=Lifecycle(),
            sees=THROUGH_PARENT if column else EVERYONE_WITH_THE_RIGHT,
            parent=column,
            title=title,
            ends=ends,
            made_by=made_by,
        ),
        **({column: link(parent, said)} if column else {}),
    )


_part(
    ResponseTarget,
    "response_target",
    "Response target",
    "response_obligations.policy.read",
    "response_obligations.policy.change",
    "priority",
    "policy_id",
    "response_policy",
    "Policy",
    ends="active",
    made_by=("dotmac_response_obligations.service:set_target",),
)
_part(
    ResponsePolicyStop,
    "response_policy_stop",
    "Stop reason",
    "response_obligations.policy.read",
    "response_obligations.policy.change",
    "stop_code",
    "policy_id",
    "response_policy",
    "Policy",
    ends=removed_only("when its policy no longer names it"),
    made_by=("dotmac_response_obligations.service:set_stops",),
)
_part(
    ResponseClockPause,
    "response_clock_pause",
    "Pause",
    "response_obligations.clock.read",
    "response_obligations.clock.change",
    "reason",
    "clock_id",
    "response_clock",
    "Clock",
    ends=kept("When a clock stood still."),
    made_by=("dotmac_response_obligations.service:_open_wait",),
)
_part(
    ResponseObservation,
    "response_observation",
    "Clock event",
    "response_obligations.clock.read",
    "response_obligations.clock.change",
    "dedup_key",
    "clock_id",
    "response_clock",
    "Clock",
    ends=kept("What a clock was told."),
    made_by=(
        "dotmac_response_obligations.service:_record",
        "dotmac_response_obligations.service:_mark_passed",
    ),
)
