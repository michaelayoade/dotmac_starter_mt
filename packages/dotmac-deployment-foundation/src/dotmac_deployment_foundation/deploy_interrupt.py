"""SIGTERM/SIGINT/SIGHUP handling for ``Executor.run`` (the deploy).

The deploy agent ends a run that outlives its budget with ``killpg(SIGTERM)``,
waits a grace, then ``killpg(SIGKILL)``. Without a handler the default SIGTERM
disposition kills Foundation before ``finally: _persist_evidence`` runs, so a
timed-out deploy leaves NO evidence record. This module is the handler.

It is a raise-once trap, not a flag. Foundation's long waits live in its own
Python (the stability window, the migrate lock retry), and a flag polled by a
loop the handler does not own would stall there past the agent's grace and be
SIGKILLed with no receipt.

* The FIRST signal records itself. If the trap is ARMED it raises
  :class:`DeploymentInterrupted`; if it is DEFERRED the raise is held until the
  deferred block exits (or until ``arm()``).
* EVERY later signal returns at once and never raises. "At most one raise per
  process" is what makes the finalization race closable: the recovery path that
  writes the evidence can no longer be interrupted.
* :class:`DeploymentInterrupted` derives from ``BaseException``, like
  ``KeyboardInterrupt``, so no ``except Exception`` or ``except
  DeploymentError`` in the package can swallow it.
* The trap installs only on the main thread. Elsewhere there is no trap and the
  behaviour is the one that existed before this module.

Stdlib only.
"""

from __future__ import annotations

import signal
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import FrameType
from typing import Any, Final, Protocol, runtime_checkable

__all__ = [
    "INTERRUPT_BUDGET_SECONDS",
    "INTERRUPT_MIN_CLEANUP_SECONDS",
    "INTERRUPT_STOP_SECONDS",
    "RUN_LABEL_KEY",
    "TRAPPED_SIGNALS",
    "DeployInterruptTrap",
    "DeploymentInterrupted",
    "InterruptCleanupEffects",
]

TRAPPED_SIGNALS: Final = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)

#: From the first signal: everything Foundation does after it (raise, evidence,
#: cleanup) must be done by then. The agent's SIGKILL comes at +60 s.
INTERRUPT_BUDGET_SECONDS: Final = 40
#: ``docker stop -t`` for each one-off container Foundation started.
INTERRUPT_STOP_SECONDS: Final = 10
#: A container is not started on when fewer than this many seconds of the
#: budget remain (one ``stop -t 10`` plus ``rm -f`` and margin).
INTERRUPT_MIN_CLEANUP_SECONDS: Final = 15
#: The per-run label on every one-off ``compose run`` container.
RUN_LABEL_KEY: Final = "dotmac.deploy_run"

_DEFERRED: Final = "deferred"
_ARMED: Final = "armed"
_DISARMED: Final = "disarmed"


class DeploymentInterrupted(BaseException):
    """A trapped signal arrived while the deploy was armed.

    NOT an ``Exception`` and NOT a ``DeploymentError``: a handler written for
    either must not be able to turn an interrupt into an ordinary failure.
    """

    def __init__(self, signum: int = 0) -> None:
        super().__init__(signum)
        self.signum = signum


@runtime_checkable
class InterruptCleanupEffects(Protocol):
    """The separate capability that stops this run's one-off containers.

    Kept apart from ``Effects`` so the main protocol is not widened.
    """

    def stop_run_containers(self, *, stop_seconds: int, deadline: float) -> int: ...


class DeployInterruptTrap:
    """Raise-once signal trap. See the module docstring."""

    def __init__(self, *, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._monotonic = monotonic
        self._previous: dict[signal.Signals, Any] = {}
        self._mode = _DISARMED
        self._fired = False
        self._raised = False
        self._fired_at = 0.0
        self._signum = 0
        self._installed = False

    # -- state --------------------------------------------------------------

    @property
    def fired(self) -> bool:
        return self._fired

    @property
    def fired_at(self) -> float:
        return self._fired_at

    @property
    def signum(self) -> int:
        return self._signum

    @property
    def installed(self) -> bool:
        return self._installed

    # -- lifecycle ----------------------------------------------------------

    def install(self) -> None:
        """Trap the signals, DEFERRED. Main thread only; otherwise a no-op."""
        if self._installed:
            return
        if threading.current_thread() is not threading.main_thread():
            return
        try:
            for number in TRAPPED_SIGNALS:
                self._previous[number] = signal.signal(number, self._handle)
        except (ValueError, OSError):
            self.restore()
            return
        self._installed = True
        self._mode = _DEFERRED

    def restore(self) -> None:
        """Put the previous handlers back. Safe to call more than once."""
        previous, self._previous = self._previous, {}
        self._installed = False
        self._mode = _DISARMED
        for number, handler in previous.items():
            try:
                signal.signal(number, handler)
            except (ValueError, OSError):  # pragma: no cover - not main thread
                pass

    def arm(self) -> None:
        """Allow the raise. A signal that arrived earlier raises NOW, once."""
        if not self._installed:
            return
        self._mode = _ARMED
        if self._fired and not self._raised:
            self._raised = True
            raise DeploymentInterrupted(self._signum)

    def disarm(self) -> None:
        """No further raise. A signal still sets ``fired``."""
        self._mode = _DISARMED

    @contextmanager
    def defer(self) -> Iterator[None]:
        """Hold the raise for the block; surface a pending one when it exits.

        If the block itself raises, the pending signal is NOT raised over it:
        the caller's ``finally`` reads ``fired`` and records the interrupt.
        """
        outer = self._mode
        if self._installed:
            self._mode = _DEFERRED
        try:
            yield
        except BaseException:
            self._mode = outer
            raise
        self._mode = outer
        if outer == _ARMED and self._fired and not self._raised:
            self._raised = True
            raise DeploymentInterrupted(self._signum)

    # -- the handler --------------------------------------------------------

    def _handle(self, signum: int, frame: FrameType | None) -> None:
        if self._fired:
            return
        self._signum = int(signum)
        self._fired_at = self._monotonic()
        self._fired = True
        if self._mode == _ARMED and not self._raised:
            self._raised = True
            raise DeploymentInterrupted(self._signum)
