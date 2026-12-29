"""What the composing app supplies to the screens and the agent's routes.

The module verifies and signs nothing itself and reads no setting: the app hands
it those as values. With nothing installed every answer refuses: no second step,
no order key, no agent routes and no versions.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from sqlalchemy.orm import Session

from dotmac_deployment_control.ports import SecondStepRequiredError

_LOOKS_LIVE = re.compile(r"live|prod|\bprd\b")


@dataclass(frozen=True, slots=True)
class Release:
    app: str
    version: str
    image: str
    commit: str
    added_at: datetime


class Releases(Protocol):
    """The app's list of versions. `add` refuses with a `ValueError`."""

    def listed(self, db: Session, app: str | None = None) -> Sequence[Release]:
        """Newest first."""
        ...

    def add(
        self, db: Session, app: str, version: str, image: str, commit: str
    ) -> None: ...


class SecondStep(Protocol):
    """True, or `SecondStepRequiredError`."""

    def __call__(
        self, *, environments: Iterable[str] = (), names: Iterable[str] = ()
    ) -> bool: ...


def no_second_step(
    *, environments: Iterable[str] = (), names: Iterable[str] = ()
) -> bool:
    raise SecondStepRequiredError(
        "This needs the second sign-in step, which is not built yet."
    )


def practice_only(environments: Iterable[str]) -> SecondStep:
    """For a practice copy, before the second step exists: "done" only for the
    declared environments, and never for anything that looks live."""
    allowed = tuple(
        name for name in environments if name and not _LOOKS_LIVE.search(name.lower())
    )

    def check(*, environments: Iterable[str] = (), names: Iterable[str] = ()) -> bool:
        if any(e not in allowed for e in environments) or any(
            _LOOKS_LIVE.search(n.lower()) for n in names
        ):
            return no_second_step()
        return True

    return check


@dataclass(frozen=True, slots=True)
class DeployHost:
    releases: Releases | None = None
    second_step: SecondStep = no_second_step
    #: The public half of the order key. The signer alone holds the rest.
    order_public: bytes | None = None
    #: `(public_key_b64, message, proof_b64)`: did that key make that proof?
    proves: Callable[[str, bytes, str], bool] | None = None
    #: The secret the agent's front door adds. Empty: no agent routes.
    agent_door_secret: str = ""
    #: The same as a SHA-256, where the plain value is not to be kept.
    agent_door_hash: str = ""
    #: What a new server is told to connect to.
    agent_address: str = ""
    #: The environments the screens offer.
    environments: tuple[str, ...] = ()


_host: DeployHost | Callable[[], DeployHost] = DeployHost()
#: Whether the application has installed it: then it is fixed for the process.
_installed = False


def install_deploy_host(host: DeployHost | Callable[[], DeployHost]) -> None:
    """A callable is asked each time: values entered on a page take effect.

    Once per process: the same again does nothing, another is refused."""
    global _host, _installed
    if _installed and host != _host:
        raise RuntimeError("a deploy host is already installed")
    _host, _installed = host, True


def deploy_host() -> DeployHost:
    return _host if isinstance(_host, DeployHost) else _host()
