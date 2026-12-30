"""What this module holds back on a restored database, for App health."""

from __future__ import annotations

from dotmac_kernel.app_health import (
    HealthContext,
    HealthLine,
    HealthSection,
    waiting_after_restore,
)
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_network_control.models import (
    ChangeStatus,
    Custody,
    DeviceAccess,
    DeviceChange,
    DeviceRestart,
    LoginMove,
    LoginMoveState,
    WireguardPeer,
)


def _waiting(context: HealthContext) -> list[HealthLine]:
    mine = context.tenant_id
    moving = (LoginMoveState.MOVING, LoginMoveState.TURNING_BACK)
    unsent = (ChangeStatus.APPROVAL, ChangeStatus.APPROVED)
    return waiting_after_restore(
        context,
        (
            (
                "device changes",
                DeviceChange.before_at,
                (DeviceChange.tenant_id == mine, DeviceChange.state.in_(unsent)),
            ),
            (
                "restarts and firmware",
                DeviceRestart.asked_at,
                (DeviceRestart.tenant_id == mine, DeviceRestart.state == "asked"),
            ),
            (
                "resets",
                DeviceAccess.custody_since,
                (
                    DeviceAccess.tenant_id == mine,
                    DeviceAccess.custody == Custody.CLEARING,
                    DeviceAccess.reset_due.is_(True),
                ),
            ),
            (
                "moves of logins",
                LoginMove.started_at,
                (LoginMove.tenant_id == mine, LoginMove.state.in_(moving)),
            ),
            (
                "shared keys",
                WireguardPeer.unsettled_since,
                (WireguardPeer.tenant_id == mine, WireguardPeer.state == "rekey"),
            ),
        ),
    )


AFTER_RESTORE = HealthSection(
    "network_control.after_restore",
    LocalizedText(
        "network_control.health.after_restore", "Network orders after a restore"
    ),
    _waiting,
    order=7,
    page="staff:network_control_device_change_list",
)
