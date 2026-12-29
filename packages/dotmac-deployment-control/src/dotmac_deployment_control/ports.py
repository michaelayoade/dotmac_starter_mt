"""Refusals and inbound values of Deployment Control.

Every refusal is a `DeploymentControlError`, so an adapter renders one family.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final
from uuid import UUID

#: What a person may do only after a second sign-in step. The module refuses
#: each unless the caller states the step was done; the adapter proves it (S6).
SECOND_STEP_ACTIONS: Final[tuple[str, ...]] = (
    "deploy",
    "try_again",
    "go_back",
    "restore",
    "update_agent",
    "abandon",
    "environment.rules",
    "server.register",
    "server.confirm",
    "server.remove",
    "server.assign",
)


class DeploymentControlError(ValueError):
    """Base: this command cannot be applied to this environment or server."""


class TransitionRefusedError(DeploymentControlError):
    """The subject is not in a state from which this transition is legal."""


class ExpectedStateError(DeploymentControlError):
    """The caller's expected status or record version does not match.

    Distinct from `TransitionRefusedError`: this one means the caller's view is
    stale, that one means the command is wrong for the subject.
    """

    def __init__(
        self,
        subject_ref: str,
        *,
        expected_status: str | None,
        actual_status: str,
        expected_version: int | None,
        actual_version: int,
    ) -> None:
        self.subject_ref = subject_ref
        self.expected_status = expected_status
        self.actual_status = actual_status
        self.expected_version = expected_version
        self.actual_version = actual_version
        super().__init__(
            f"{subject_ref} has moved: caller expected "
            f"status={expected_status!r} version={expected_version} but it is "
            f"status={actual_status!r} version={actual_version}"
        )


class DeploymentInProgressError(TransitionRefusedError):
    """The environment already has an active deployment; it is named here."""

    def __init__(self, target_ref: str, deployment_id: UUID, order_number: int) -> None:
        self.deployment_id = deployment_id
        self.order_number = order_number
        super().__init__(
            f"environment {target_ref!r} already has an active deployment: "
            f"order {order_number} ({deployment_id})"
        )


class ReportRefusedError(DeploymentControlError):
    """A server's report does not belong to the order it names, or contradicts
    what was already recorded."""


class SecondPersonRequiredError(DeploymentControlError):
    """This environment wants the go from someone other than who asked."""


class SecondStepRequiredError(TransitionRefusedError):
    """The caller did not say the person passed the second sign-in step."""


class ImageSetRefusedError(DeploymentControlError):
    """A declared image set is not a set of exactly identified images."""


class DigestEncodingError(DeploymentControlError):
    """A value offered as a digest is not one."""


@dataclass(frozen=True, slots=True)
class DesiredDeployment:
    """The specification an environment should converge on.

    `spec` is opaque to this module: it carries the values the app declares and
    nothing here interprets them. It must never carry a secret.
    """

    release_ref: str
    spec: Mapping[str, Any] = field(default_factory=dict)
    licence_ref: str | None = None
    brand_profile_ref: str | None = None
    #: `None` means no image set was declared; `()` means it authorizes none.
    images: Sequence[Any] | None = None


__all__ = [
    "DeploymentControlError",
    "DeploymentInProgressError",
    "DesiredDeployment",
    "DigestEncodingError",
    "ExpectedStateError",
    "ImageSetRefusedError",
    "ReportRefusedError",
    "TransitionRefusedError",
]
