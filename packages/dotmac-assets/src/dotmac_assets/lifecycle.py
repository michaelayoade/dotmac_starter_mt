"""Pure expected-state transition guards for durable assets."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TypeVar

from dotmac_assets.contracts import (
    AssetState,
    AssignmentStatus,
    MaintenanceStatus,
)


class AssetLifecycleError(ValueError):
    """Base for deterministic asset lifecycle refusals."""


class StaleState(AssetLifecycleError):
    """The aggregate no longer has the state the caller reviewed."""


class InvalidTransition(AssetLifecycleError):
    """The requested lifecycle edge is not permitted."""


#: What maintenance and a hand-out move by themselves; the actions of the
#: definition (``models``) name the other moves.
_ASSET_TRANSITIONS: Mapping[AssetState, frozenset[AssetState]] = {
    AssetState.REGISTERED: frozenset(
        {AssetState.IN_SERVICE, AssetState.OUT_OF_SERVICE, AssetState.RETIRED}
    ),
    AssetState.IN_STORE: frozenset({AssetState.IN_SERVICE}),
    AssetState.IN_SERVICE: frozenset({AssetState.OUT_OF_SERVICE, AssetState.RETIRED}),
    AssetState.OUT_OF_SERVICE: frozenset({AssetState.IN_SERVICE, AssetState.RETIRED}),
    AssetState.FAULTY: frozenset(),
    AssetState.UNDER_REPAIR: frozenset(),
    AssetState.RETIRED: frozenset({AssetState.DISPOSED}),
    AssetState.DISPOSED: frozenset(),
}

_ASSIGNMENT_TRANSITIONS: Mapping[AssignmentStatus, frozenset[AssignmentStatus]] = {
    AssignmentStatus.ACTIVE: frozenset(
        {
            AssignmentStatus.RETURNED,
            AssignmentStatus.TRANSFERRED,
            AssignmentStatus.LOST,
        }
    ),
    AssignmentStatus.RETURNED: frozenset(),
    AssignmentStatus.TRANSFERRED: frozenset(),
    AssignmentStatus.LOST: frozenset(),
}

_MAINTENANCE_TRANSITIONS: Mapping[MaintenanceStatus, frozenset[MaintenanceStatus]] = {
    MaintenanceStatus.SCHEDULED: frozenset(
        {MaintenanceStatus.IN_PROGRESS, MaintenanceStatus.CANCELLED}
    ),
    MaintenanceStatus.IN_PROGRESS: frozenset(
        {MaintenanceStatus.COMPLETED, MaintenanceStatus.CANCELLED}
    ),
    MaintenanceStatus.COMPLETED: frozenset(),
    MaintenanceStatus.CANCELLED: frozenset(),
}

StateT = TypeVar("StateT")


def _transition(
    current: StateT,
    requested: StateT,
    *,
    expected: StateT,
    allowed: Mapping[StateT, frozenset[StateT]],
    label: str,
) -> StateT:
    if current != expected:
        raise StaleState(
            f"{label} expected {getattr(expected, 'value', expected)}, "
            f"found {getattr(current, 'value', current)}"
        )
    targets = allowed[current]
    if requested not in targets:
        suffix = "terminal" if not targets else "invalid"
        raise InvalidTransition(
            f"{label} transition {getattr(current, 'value', current)} -> "
            f"{getattr(requested, 'value', requested)} is {suffix}"
        )
    return requested


def transition_asset(
    current: AssetState,
    requested: AssetState,
    *,
    expected: AssetState,
) -> AssetState:
    return _transition(
        current,
        requested,
        expected=expected,
        allowed=_ASSET_TRANSITIONS,
        label="asset state",
    )


def transition_assignment(
    current: AssignmentStatus,
    requested: AssignmentStatus,
    *,
    expected: AssignmentStatus,
) -> AssignmentStatus:
    return _transition(
        current,
        requested,
        expected=expected,
        allowed=_ASSIGNMENT_TRANSITIONS,
        label="assignment state",
    )


def transition_maintenance(
    current: MaintenanceStatus,
    requested: MaintenanceStatus,
    *,
    expected: MaintenanceStatus,
) -> MaintenanceStatus:
    return _transition(
        current,
        requested,
        expected=expected,
        allowed=_MAINTENANCE_TRANSITIONS,
        label="maintenance state",
    )


__all__ = [
    "AssetLifecycleError",
    "InvalidTransition",
    "StaleState",
    "transition_asset",
    "transition_assignment",
    "transition_maintenance",
]
