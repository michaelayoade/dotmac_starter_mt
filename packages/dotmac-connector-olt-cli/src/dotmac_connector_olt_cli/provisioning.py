"""The provisioning seam of an OLT change: plan, apply, observe, cancel.

Writing logs in with its own account; the reading account never writes.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from dotmac_device_cli import CliSession, Profile
from dotmac_integration.device_sessions import DeviceBusy
from dotmac_integration.spi import (
    ProvisionApplyRequest,
    ProvisionCancelRequest,
    ProvisioningResult,
    ProvisionObserveRequest,
    ProvisionPlanRequest,
    ProvisionPlanResult,
    ProvisionResultStatus,
)

from dotmac_connector_olt_cli import writes

WRITE_USERNAME: Final = "write_username"
WRITE_PASSWORD: Final = "write_password"


def _result(status: ProvisionResultStatus, code: str = "") -> ProvisioningResult:
    return ProvisioningResult(status=status, error_code=code or None, evidence={})


def _said(said: writes.Said) -> ProvisioningResult:
    status = {
        "done": ProvisionResultStatus.SUCCEEDED,
        "refused": ProvisionResultStatus.TERMINAL,
        "unsure": ProvisionResultStatus.AMBIGUOUS,
    }[said.outcome]
    return _result(status, said.code)


class OltChanges:
    def __init__(self, reads: Any) -> None:
        #: Shares how a device is named, leased and logged in to.
        self._reads = reads

    def plan(self, request: ProvisionPlanRequest) -> ProvisionPlanResult:
        return ProvisionPlanResult(plan_hash=request.plan_hash, steps=request.steps)

    def apply(self, request: ProvisionApplyRequest) -> ProvisioningResult:
        step: Mapping[str, object] = request.step.input
        operation = step.get("operation")
        refused = ProvisionResultStatus.TERMINAL
        if operation not in (writes.ADD, writes.SAVE):
            return _result(refused, "invalid_step")
        wanted = writes.wanted_of(step) if operation == writes.ADD else None
        if operation == writes.ADD and wanted is None:
            return _result(refused, "invalid_step")
        device = self._reads.device(request.config, request.secrets, step)
        if device is None:
            return _result(refused, "config_invalid")
        profile: Profile = device.profile
        model = str(request.config.get("model", ""))
        firmware = str(request.config.get("firmware", ""))
        writer = writes.writer_for(profile, model, firmware)
        if writer is None:
            return _result(refused, "no_recording")
        username = request.config.get(WRITE_USERNAME)
        password = request.secrets.get(WRITE_PASSWORD)
        if not (isinstance(username, str) and username) or not (
            isinstance(password, str) and password
        ):
            return _result(refused, "no_write_login")

        def change(session: CliSession) -> writes.Said:
            if not writes.same_version(session, profile, model, firmware):
                return writes.Said("refused", "other_version")
            if wanted is None:
                return writes.save(writer, session)
            return writes.add(writer, session, wanted)

        try:
            said = self._reads.with_session(device, username, password, change)
        except DeviceBusy:
            return _result(ProvisionResultStatus.RETRYABLE, "device_busy")
        if said is None:  # no session: nothing was sent
            return _result(ProvisionResultStatus.RETRYABLE, "no_session")
        return _said(said)

    def observe(self, request: ProvisionObserveRequest) -> ProvisioningResult:
        """A lost answer is for a person: the module reads the place itself."""
        return _result(ProvisionResultStatus.AMBIGUOUS, "answer_lost")

    def cancel(self, request: ProvisionCancelRequest) -> ProvisioningResult:
        return _result(ProvisionResultStatus.AMBIGUOUS, "not_withdrawn")


__all__ = ["WRITE_PASSWORD", "WRITE_USERNAME", "OltChanges"]
