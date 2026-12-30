"""The pages of device changes: how a device is reached, what it should be,
its changes and group changes.

A form writes only through ``desired``'s commands. Approving, cancelling and
stopping are actions; sending is the job's.
"""

from __future__ import annotations

import enum
import json
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import record_kind
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.command_guard import under_a_rule
from dotmac_kernel.dataset_query import among, computed
from dotmac_kernel.datasets import ColumnType, Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    action,
    choice,
    day,
    existing,
    flag,
    kept,
    kind,
    lets_go,
    link,
    moment,
    moved_by_facts,
    none,
    reference,
    removed_only,
    secret,
    shown_to,
    steps,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    FieldError,
    FieldErrors,
    FilterSpec,
    ListContext,
)
from dotmac_kernel.models import Party
from dotmac_kernel.needs import must, together
from dotmac_kernel.record_actions import Act, GivenFile, Locked, give
from dotmac_kernel.records import RelationSpec
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import (
    SettingChangeContext,
    resolve_value,
    write_owned,
)
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select
from sqlalchemy.orm import Session, object_session

from dotmac_network_control import (
    acts,
    checks,
    configs,
    connections,
    custody_events,
    desired,
    kinds,
    message_page,
    own_values,
    peers,
    presets,
    reasons,
    sending,
    settings,
)
from dotmac_network_control.capabilities import SENDING_CAPABILITIES
from dotmac_network_control.models import (
    AcsCallIn,
    CallInState,
    ChangeStatus,
    ConfigComparison,
    ConfigComparisonLine,
    ConfigCopy,
    ConfigDownload,
    ConfigLine,
    Custody,
    DeviceAccess,
    DeviceChange,
    DeviceCustodyEvent,
    DeviceFirmware,
    DevicePreset,
    DevicePresetDevice,
    DeviceRestart,
    DeviceRollout,
    DeviceSecret,
    DeviceSection,
    LoginMove,
    LoginMoveState,
    MessagePageRule,
    OltProfile,
    RolloutStatus,
    SendPolicy,
    SignInProfile,
    SignIns,
    WireguardPeer,
)
from dotmac_network_control.retire import (
    BRING_BACK_OLT_PROFILE,
    BRING_BACK_PRESET,
    RETIRE_OLT_PROFILE,
    RETIRE_PRESET,
)
from dotmac_network_control.sections import OLT_WISH, SectionError, section_of
from dotmac_network_control.tasks import carrier

_SHOWN: Final = Use.LIST | Use.PAGE
_NAMED: Final = _SHOWN | Use.SEARCH
_PICKED: Final = _SHOWN | Use.FILTER
_PAGE: Final = Use.PAGE
_MADE: Final = Use.CREATE
_EDIT: Final = Use.CREATE | Use.CHANGE
_APPROVE: Final = "network_control.device_change.approve"
#: Turning sending on and taking logins over. Held by nobody at the start.
SEND: Final = "network_control.sending.change"


def _right(name: str, what: str) -> dict[str, str]:
    return {
        "read": f"network_control.{name}.read",
        "change": f"network_control.{name}.{what}",
    }


for _model in (
    DeviceSecret,
    DeviceSection,
    DeviceRestart,
    DeviceFirmware,
    DevicePreset,
    DevicePresetDevice,
    OltProfile,
    ConfigLine,
    ConfigComparison,
    ConfigComparisonLine,
):
    audited(record=False)(_model)
# steps and no history: each says why (D-1055)
audited(record=False, because="Its moves stand in the custody history.")(DeviceAccess)
audited(
    record=False,
    because="Each change is its own row that stays, with who asked, who "
    "approved, when and why.",
)(DeviceChange)
audited(record=False, because="It and its changes say who made it and why it stopped.")(
    DeviceRollout
)
audited(record=False, private=("kept_ref", "sha256", "fingerprint"))(ConfigCopy)
audited(record=False, private=("sha256",))(ConfigDownload)
audited(record=False)(SendPolicy)
audited()(MessagePageRule)

existing(
    MessagePageRule,
    kind(
        "message_page_rule",
        "Message page rule",
        # its own: two kinds on one right would be one list of data
        read="network_control.message_page_rule.read",
        change=SEND,
        ends="is_active",
        lifecycle=none("in use or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="target_ref",
        never_from_file="It decides who is shown the message page. Set on its page.",
    ),
    forms=True,
    scope=text("Applies to", 8, uses=_PICKED),
    target_ref=text("Plan, group, place or service", 200, uses=_NAMED),
    allow=flag("Shows the message page", False, uses=_PICKED | Use.CHANGE),
    grounds=text("Why", 120, uses=_SHOWN | _MADE | Use.CHANGE),
    is_active=flag("In use", True, uses=_PICKED | Use.CHANGE),
)

existing(
    DeviceFirmware,
    kind(
        "device_firmware",
        "Firmware image",
        **_right("device_firmware", "change"),
        ends="is_active",
        lifecycle=none("in use or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        plural="Firmware images",
    ),
    forms=True,
    name=text("Name", 120, uses=_SHOWN | Use.SEARCH | Use.CREATE),
    file_name=text("File on the device server", 160, uses=_SHOWN | Use.CREATE),
    sha256=text("Checksum", 64, uses=Use.PAGE | Use.CREATE),
    version=text("Version it brings", 80, uses=_SHOWN | Use.CREATE),
    version_path=text(
        "Device value that says the version", 256, uses=Use.PAGE | Use.CREATE
    ),
    is_active=flag("In use", True, uses=_PICKED | Use.CHANGE),
)

# No recycle bin: retiring by a day is its removal. A retired one stays readable
# and is not offered for a new choice (``ends=True`` on the day).
existing(
    DevicePreset,
    kind(
        "device_preset",
        "Preset",
        **_right("device_preset", "change"),
        ends="retired_on",
        lifecycle=none("moved by its actions"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        must=(together("match_path", "match_value"),),
    ),
    forms=True,
    name=text("Name", 120, uses=_SHOWN | Use.SEARCH | Use.CREATE),
    connection=text("Device server connection", 160, uses=_SHOWN),
    match_path=text("Only where this device value", 256, uses=_PAGE | _MADE),
    match_value=text("Is", 120, uses=_PAGE | _MADE),
    parameters=text("Values", uses=_PAGE | _MADE),
    state=text("Status", 16, uses=_PICKED),
    retired_on=day("Retired on", uses=_PICKED, ends=True),
)
existing(
    DevicePresetDevice,
    kind(
        "device_preset_device",
        "Matched device",
        **_right("device_preset_device", "change"),
        ends=removed_only("its preset's devices are asked for again"),
        lifecycle=none("found by its preset"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="device_ref",
    ),
    forms=True,
    preset_id=link("device_preset", "Preset", uses=_PICKED),
    access_id=link("device_access", "Device", uses=_SHOWN),
    device_ref=text("Serial or name", 120, uses=_NAMED),
    state=text("Matches", 16, uses=_PICKED),
)

# No recycle bin: retiring by a day is its removal. A retired one stays readable
# and is not offered for a new choice (``ends=True`` on the day).
existing(
    OltProfile,
    kind(
        "olt_profile",
        "OLT profile set",
        **_right("olt_profile", "change"),
        ends="retired_on",
        lifecycle=none("in use as long as it is there"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
    ),
    forms=True,
    name=text("Name", 120, uses=_SHOWN | Use.SEARCH | _EDIT),
    line_profile=whole("Line profile", uses=_SHOWN | _EDIT),
    service_profile=whole("Service profile", uses=_SHOWN | _EDIT),
    vlan=whole("VLAN", uses=_SHOWN | _EDIT),
    user_vlan=whole("User VLAN", uses=_SHOWN | _EDIT),
    traffic_profile=whole("Traffic profile", uses=_SHOWN | _EDIT),
    retired_on=day("Retired on", uses=_PICKED, ends=True),
)

existing(
    WireguardPeer,
    kind(
        "wireguard_peer",
        "WireGuard peer",
        **_right("wireguard_peer", "change"),
        ends=kept("Taken off the router; the record stays."),
        lifecycle=none("moved by its actions"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        plural="WireGuard peers",
    ),
    forms=True,
    access_id=link("device_access", "Router", uses=_PICKED | _MADE),
    name=text("Name", 60, uses=_NAMED | _MADE),
    interface=text("Interface", 64, uses=_SHOWN | _MADE),
    public_key=text("Public key", 64, uses=_PAGE | _EDIT),
    allowed_address=text("Allowed addresses", 300, uses=_SHOWN | _EDIT),
    endpoint_address=text("Endpoint", 200, uses=_PAGE | _EDIT),
    endpoint_port=whole("Endpoint port", uses=_PAGE | _EDIT),
    keepalive_seconds=whole("Keepalive seconds", uses=_PAGE | _EDIT),
    preshared_key_secret_sealed=secret(
        "Shared key",
        changed="key_changed_at",
        clearing="Clearing the key of a peer on its router takes the peer off and "
        "puts it back, as two changes, and the line behind it is down in between. "
        "Where device changes wait for approval, each of the two needs its own and "
        "neither is sent before both have it. Where they don't, this press takes "
        "the line down and up again. Don't clear the key of a peer that carries the "
        "way to its own router: the router could not be reached to put it back.",
    ),
    key_changed_at=moment("Set at", uses=_SHOWN),
    state=text("Status", 8, uses=_PICKED),
)

existing(
    SignInProfile,
    kind(
        "sign_in_profile",
        "Sign-in profile",
        **_right("sign_in_profile", "change"),
        ends="is_active",
        lifecycle=none("in use or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        plural="Sign-in profiles",
    ),
    forms=True,
    name=text("Name", 120, uses=_NAMED | _EDIT),
    service_kind=text("Kind of service", 64, uses=_PICKED | _MADE),
    idle_timeout_seconds=whole("Idle seconds before sign-off", uses=_SHOWN | _EDIT),
    simultaneous_use=whole("Sessions at once", uses=_SHOWN | _EDIT),
    server_group=text("Group on the server", 64, uses=_SHOWN | _EDIT),
    is_active=flag("In use", True, uses=_PICKED | Use.CHANGE),
)


def _custody_step(code: str, label: str, froms: tuple[str, ...], to: str) -> Any:
    """A move of custody the module's own functions make, for itself or another
    module (``desired._custody``): for the job only, so nobody's button."""
    return action(
        code,
        label,
        right="network_control.device_access.change",
        from_states=froms,
        to=to,
        job_only=True,
        follows=("network_run",),
        undone_by="can't be undone, because the device is moved on instead",
    )


existing(
    DeviceAccess,
    kind(
        "device_access",
        "Device connection",
        **_right("device_access", "change"),
        lifecycle=steps(
            "custody",
            start="ok",
            running=("ok", "off_service", "clearing", "to_look_at"),
            open={
                name: ("off_service", "to_look_at")
                for name in ("address", "remote_ref")
            },
            actions=(
                action(
                    "received",
                    "Received back",
                    right="network_control.device_access.clear",
                    from_states=("off_service",),
                    to="clearing",
                    undone_by=(
                        "can't be undone, because the device is in hand and is cleared"
                    ),
                ),
                action(
                    "cleared",
                    "Reset by hand and checked",
                    right="network_control.device_access.clear",
                    from_states=("to_look_at",),
                    to="clearing",
                    reason=True,
                    undone_by=(
                        "can't be undone, because the device was looked at and is "
                        "cleared"
                    ),
                ),
                _custody_step(
                    "taken_off", "Taken off a service", ("ok",), "off_service"
                ),
                _custody_step("handed_back", "Handed back", ("off_service",), "ok"),
                _custody_step("taken_back", "Taken back", ("off_service",), "clearing"),
                _custody_step(
                    "reset_confirmed", "Confirmed clear", ("clearing",), "ok"
                ),
                _custody_step(
                    "needs_a_look", "To look at", ("clearing",), "to_look_at"
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="device_ref",
        plural="Device connections",
        shown=(
            # a customer sees their own device in service, and gives its home network
            shown_to(
                "customer",
                fields=("device_ref",),
                account="account_id",
                only={"custody": ("ok",), "device_type": kinds.codes("home")},
                secrets=(
                    "lan_address",
                    "lan_dns",
                    "lan_mask",
                    "lan_pool_end",
                    "lan_pool_start",
                    "wifi_key",
                    "wifi_name",
                ),
                needs="services",
                # the two switches are the module's settings, asked by the command
                follows=(
                    (
                        "change",
                        "Customers change their own Wi-Fi; their home network",
                    ),
                ),
            ),
        ),
        must=(must("remote_ref", when=(("device_type", "is", "acs"),)),),
        never_from_file=(
            "It gives the system access to a device: set on the device's page."
        ),
        ends=kept("A device not coming back is marked, not removed."),
    ),
    forms=True,
    device_ref=text("Device", 120, uses=_NAMED | _MADE),
    device_type=text("Type", 16, uses=_PICKED),
    connection=text("Connection", 160, uses=_PICKED),
    address=text("Address", 64, uses=_NAMED | _EDIT),
    remote_ref=text("Id on the ACS", 200, uses=_PAGE | _EDIT),
    account_id=reference(
        "Customer account",
        why="an account of the customers module, which this one does not need",
    ),
    custody=choice("Hand out", Custody, uses=_PICKED),
    custody_because=text("To look at because", 120, uses=_PAGE),
    custody_since=moment("Since", uses=_PAGE),
    config_asked=flag("Configuration asked for", False, uses=_PAGE),
    config_checked_at=moment("Configuration checked", uses=_PAGE),
    config_failed=text("Configuration not kept because", 120, uses=_PAGE),
    writing=text("Writing to it", 120, uses=_PAGE),
    unsaved_since=moment("Unsaved changes since", uses=_PAGE),
    takes_sign_ins=choice(
        "Takes sign-ins (empty counts as yes)", SignIns, uses=_PAGE | _EDIT
    ),
    gives_no_ipv6=flag("Hands out no IPv6 itself", False, uses=_PAGE | _EDIT),
    sign_in_address=text(
        "Address the login server sees, if another", 64, uses=_PAGE | _EDIT
    ),
    sign_ins_seen_at=moment("Sign-ins seen here", uses=_PAGE),
    message_page_said=text("Message page", 200, uses=_PAGE),
    message_page_missing=text("Not ready for the message page", 200, uses=_PAGE),
    message_page_checked_at=moment("Read for the message page", uses=_PAGE),
    moved_from=text("Still on another sign-in server", 160, uses=_PICKED),
)

existing(
    DeviceSecret,
    kind(
        "device_secret",
        "Device password",
        **_right("device_secret", "change"),
        ends=removed_only("its device is taken back"),
        lifecycle=none("kept until the device is taken back"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="path",
        plural="Device passwords",
        never_from_file=(
            "A device password is typed on its page, never loaded from a file."
        ),
    ),
    forms=True,
    access_id=link("device_access", "Device", uses=_PICKED | _MADE),
    path=text("Device value", 300, uses=_NAMED | _EDIT),
    value_secret_sealed=secret("Password or key", changed="changed_at"),
    changed_at=moment("Set at", uses=_SHOWN),
)

existing(
    DeviceSection,
    kind(
        "device_section",
        "Wished setting",
        **_right("device_section", "change"),
        lifecycle=none("kept while wished"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="section",
        plural="Wished settings",
        ends=kept("Taking the device back empties it."),
        never_from_file="What is wished here is sent to equipment.",
    ),
    forms=True,
    section=text("Part", 160, uses=_NAMED | _MADE),
    access_id=link("device_access", "Device", uses=_PICKED | _MADE),
    wanted=text("Wished", uses=_PAGE | _EDIT),
    seen=text("Last seen", uses=_PAGE),
    difference=text("Differs in", uses=_SHOWN),
    seen_at=moment("Seen at", uses=_SHOWN),
    look_asked=flag("Look again", True, uses=_SHOWN | Use.CHANGE),
    look_failed=text("Not seen because", 120, uses=_PAGE),
)


def _change_step(code: str, label: str, froms: tuple[str, ...], to: str) -> Any:
    """A move of a change the module's own functions make (``desired.move_change``):
    for the job only, so nobody's button."""
    return action(
        code,
        label,
        right="network_control.device_change.change",
        from_states=froms,
        to=to,
        job_only=True,
        follows=("network_run",),
        undone_by="can't be undone, because a new change is made",
    )


existing(
    DeviceChange,
    kind(
        "device_change",
        "Device change",
        **_right("device_change", "change"),
        lifecycle=steps(
            "state",
            start="approval",
            running=("approval", "approved", "waiting", "unknown"),
            actions=(
                action(
                    "approve",
                    "Approve",
                    right=_APPROVE,
                    from_states=("approval",),
                    to="approved",
                    decides=True,
                    undone_by="cancel",
                ),
                lets_go(
                    action(
                        "cancel",
                        "Cancel",
                        right="network_control.device_change.change",
                        from_states=("approval", "approved", "unknown"),
                        to="cancelled",
                        reason=True,
                        undone_by="can't be undone, because a new change is made",
                    )
                ),
                _change_step("sent", "Sent", ("approved",), "waiting"),
                _change_step("done", "Carried out", ("waiting", "unknown"), "done"),
                _change_step("refused", "Refused", ("waiting", "unknown"), "refused"),
                _change_step(
                    "not_sent",
                    "Not sent",
                    ("approval", "approved", "waiting", "unknown"),
                    "not_sent",
                ),
                _change_step("answer_lost", "Answer lost", ("waiting",), "unknown"),
                _change_step(
                    "cancelled_by_system",
                    "Cancelled by the system",
                    ("approval", "approved", "unknown"),
                    "cancelled",
                ),
            ),
            # a change that waits for nobody is planned already approved
            may_start=("approved",),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="title",
        plural="Device changes",
        never_from_file="It asks for a change on equipment.",
        ends=kept("A change is cancelled or done; it stays."),
    ),
    forms=True,
    title=text("Change", 200, uses=_NAMED | Use.CHANGE),
    access_id=link("device_access", "Device", uses=_PICKED),
    section_id=link("device_section", "Wished setting", uses=_PICKED | _MADE),
    state=choice("Status", ChangeStatus, uses=_PICKED),
    reason=text("Reason", 120, uses=_PAGE),
    requested_by=text("Asked by", 200, uses=_PAGE),
    approved_by=text("Approved by", 200, uses=_PAGE),
    rollout_id=link("device_rollout", "Group change", uses=_PICKED),
    before_at=moment("Planned from a look at", uses=_PAGE),
)

existing(
    DeviceRollout,
    kind(
        "device_rollout",
        "Group change",
        **_right("device_rollout", "change"),
        lifecycle=steps(
            "state",
            start="running",
            running=("running",),
            actions=(
                lets_go(
                    action(
                        "stop",
                        "Stop",
                        right="network_control.device_rollout.change",
                        from_states=("running",),
                        to="stopped",
                        reason=True,
                        by_rule=True,
                        undone_by="can't be undone, because a new rollout is made",
                    )
                ),
                action(
                    "stopped_by_system",
                    "Stopped by the system",
                    right="network_control.device_rollout.change",
                    from_states=("running",),
                    to="stopped",
                    job_only=True,
                    follows=("network_run",),
                    undone_by="can't be undone, because a new rollout is made",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        plural="Group changes",
        never_from_file="It starts changing equipment as soon as it is made.",
        ends=kept("A rollout is stopped or done; it stays."),
    ),
    forms=True,
    name=text("Name", 160, uses=_NAMED | _EDIT),
    section=text("Part", 160, uses=_PICKED | _MADE),
    state=choice("Status", RolloutStatus, uses=_PICKED),
    stopped_because=text("Stopped because", 120, uses=_PAGE),
)


existing(
    DeviceRestart,
    kind(
        "device_restart",
        "Device request",
        read="network_control.device_restart.read",
        change="network_control.device_restart.change",
        lifecycle=none("moved by the job that carries it out"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="what",
        ends=kept("Who asked, why and how it ended."),
    ),
    forms=True,
    what=text("What", 16, uses=_PICKED),
    access_id=link("device_access", "Device", uses=_PICKED),
    why=text("Reason", 240, uses=_PAGE),
    asked_by=text("Asked by", 200, uses=_PAGE),
    asked_at=moment("Asked", uses=_PICKED | Use.SORT),
    state=text("Status", 16, uses=_PICKED),
    because=text("Because", 120, uses=_PAGE),
    target=text("Aimed at", 253, uses=_PAGE),
    answer=text("Found", 4000, uses=_PAGE),
)


def _read_only(name: str) -> dict[str, str]:
    return _right(name, "change")


existing(
    ConfigCopy,
    kind(
        "config_copy",
        "Kept configuration",
        **_read_only("config_copy"),
        ends=removed_only("past the number and age kept; a device's newest stays"),
        lifecycle=none("kept by the number and age set"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="taken_at",
        plural="Kept configurations",
    ),
    forms=True,
    private=("kept_ref", "sha256", "fingerprint"),
    taken_at=moment("Changed", uses=_PICKED | Use.SORT),
    access_id=link("device_access", "Device", uses=_PICKED),
    seen_at=moment("Still the same at", uses=_SHOWN),
    line_count=whole("Lines", uses=_SHOWN),
    size=whole("Bytes", uses=_PAGE),
)

existing(
    ConfigLine,
    kind(
        "config_line",
        "Configuration line",
        **_read_only("config_line"),
        ends=removed_only("its configuration goes"),
        lifecycle=none("kept with its configuration"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="line",
        plural="Configuration lines",
    ),
    forms=True,
    number=whole("Line", uses=_SHOWN | Use.SORT),
    line=text("Text", 2000, uses=_NAMED),
    copy_id=link("config_copy", "Configuration", uses=_PICKED),
)

existing(
    ConfigComparison,
    kind(
        "config_comparison",
        "Comparison",
        **_read_only("config_comparison"),
        ends=removed_only("a configuration it compares goes"),
        lifecycle=none("made again when asked"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="made_at",
        plural="Comparisons",
    ),
    forms=True,
    made_at=moment("Compared at", uses=_PICKED | Use.SORT),
    newer_id=link("config_copy", "Later configuration", uses=_PICKED),
    older_id=link("config_copy", "Earlier configuration", uses=_PICKED),
    differences=whole("Differences", uses=_SHOWN),
)


class Mark(enum.StrEnum):
    SAME = "same"
    ADDED = "added"
    REMOVED = "removed"
    CHANGED = "changed"


existing(
    ConfigComparisonLine,
    kind(
        "config_comparison_line",
        "Compared line",
        **_read_only("config_comparison_line"),
        ends=removed_only("its comparison goes"),
        lifecycle=none("kept with its comparison"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="line",
        plural="Compared lines",
    ),
    forms=True,
    number=whole("Line", uses=_SHOWN | Use.SORT),
    mark=choice("Difference", Mark, uses=_PICKED),
    line=text("Text", 2000, uses=_NAMED),
    comparison_id=link("config_comparison", "Comparison", uses=_PICKED),
)

existing(
    ConfigDownload,
    kind(
        "config_download",
        "Raw download",
        **_read_only("config_download"),
        lifecycle=none("a record of what happened"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="downloaded_at",
        plural="Raw downloads",
        fixed="Who took a configuration with its secrets.",
        ends=kept("Who took a configuration with its secrets."),
    ),
    forms=True,
    private=("sha256",),
    downloaded_at=moment("Downloaded", uses=_PICKED | Use.SORT),
    access_id=link("device_access", "Device", uses=_PICKED),
    downloaded_by=text("By", 200, uses=_SHOWN),
    copy_taken_at=moment("Configuration of", uses=_SHOWN),
    reason=text("Reason", 500, uses=_PAGE),
)


_TARGET: Final = ActionField(
    "target",
    acts.word("ask.target", "Address or name"),
    required=True,
    max_length=253,
)
_WHY: Final = ActionField(
    "why", acts.word("ask.why", "Reason"), "textarea", required=True, max_length=240
)


def _reset_shows(ctx: ListContext, record_id: Any) -> list[tuple[Any, str]]:
    """The device the question is about; whose it is stands in its box."""
    access = acts.access_of(ctx, UUID(str(record_id)))
    if access is None:
        return []
    return [(acts.word("shown.device", "Device"), access.device_ref)]


_ACTIONS: Final = (
    record_kind.action(
        "keep_configuration",
        acts.word("action.keep_configuration", "Keep configuration now"),
        acts.ACT,
        lambda ctx, record_id, values: configs.ask(ctx, record_id),
        confirm=acts.word("confirm.keep_configuration", "Read its configuration?"),
        refusals=(configs.NOT_THIS,),
    ),
    record_kind.action(
        "look_now",
        acts.word("action.look_now", "Look now"),
        acts.ACT,
        lambda ctx, record_id, values: acts.look(ctx, record_id),
        confirm=acts.word("confirm.look_now", "Read this device again?"),
        refusals=(acts.CANNOT,),
    ),
    record_kind.action(
        "reboot",
        acts.word("action.reboot", "Restart"),
        acts.ACT,
        lambda ctx, record_id, values: acts.restart(ctx, record_id, "reboot", values),
        ask=(_WHY,),
        refusals=(acts.CANNOT,),
        confirm=acts.word("confirm.reboot", "Restart this device?"),
    ),
    record_kind.action(
        "factory_reset",
        acts.word("action.factory_reset", "Factory reset"),
        acts.ACT,
        lambda ctx, record_id, values: acts.restart(
            ctx, record_id, "factory_reset", values
        ),
        ask=(acts.customer_question(acts.access_of), _WHY),
        shows=_reset_shows,
        refusals=(acts.CANNOT, acts.ANOTHER),
        confirm=acts.word("confirm.factory_reset", "Its settings are wiped. Reset it?"),
    ),
    record_kind.action(
        "connected_devices",
        acts.word("action.connected_devices", "List connected devices"),
        acts.HOMES,
        lambda ctx, record_id, values: acts.check(
            ctx, record_id, checks.CONNECTED, "", values["why"]
        ),
        ask=(_WHY,),
        refusals=(acts.CANNOT, acts.NO_CHECK),
        confirm=acts.word("confirm.connected_devices", "Ask this device?"),
    ),
    record_kind.action(
        "ping",
        acts.word("action.ping", "Ping from it"),
        acts.ACT,
        lambda ctx, record_id, values: acts.check(
            ctx, record_id, "ping", values["target"]
        ),
        ask=(_TARGET,),
        refusals=(acts.CANNOT, acts.NO_CHECK),
    ),
    record_kind.action(
        "traceroute",
        acts.word("action.traceroute", "Traceroute from it"),
        acts.ACT,
        lambda ctx, record_id, values: acts.check(
            ctx, record_id, "traceroute", values["target"]
        ),
        ask=(_TARGET,),
        refusals=(acts.CANNOT, acts.NO_CHECK),
    ),
    record_kind.action(
        "wifi_name",
        acts.word("action.wifi_name", "Change Wi-Fi name"),
        acts.WIFI,
        lambda ctx, record_id, values: acts.wifi_name(ctx, record_id, values["name"]),
        ask=(
            ActionField(
                "name",
                acts.word("ask.wifi_name", "Wi-Fi name"),
                required=True,
                max_length=32,
            ),
        ),
        refusals=(acts.CANNOT,),
    ),
)


# ── sending to a sign-in server ─────────────────────────────────────────────

existing(
    SendPolicy,
    kind(
        "sending",
        "Sending to equipment",
        read="network_control.sending.read",
        change=SEND,
        lifecycle=none("turned on and off by its actions"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="connection",
        plural="What may be sent",
        ends=kept("Turned off, never removed."),
        never_from_file="It decides what may be sent to equipment.",
    ),
    forms=True,
    connection=text("Connection", 160, uses=_NAMED),
    connection_id=reference(
        "Chosen connection",
        why="a connection of the integrator, which this one does not need",
    ),
    mode=text("Sends", 8, uses=_PICKED),
    only_writer=flag("Only writer of the server", False, uses=_SHOWN),
    unpaid_off=flag("Non-payment may switch off", False, uses=_SHOWN),
    stopped_at=moment("Stopped", uses=_SHOWN),
    stopped_why=text("Stopped because", 120, uses=_SHOWN),
    waiting_back=whole("Waiting to be put back on", uses=_SHOWN),
    waiting_since=moment("Waiting since", uses=_SHOWN),
)


def _policy_of(ctx: ListContext, record_id: UUID) -> SendPolicy:
    row = ctx.db.get(SendPolicy, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ConflictError("not found")
    return row


def _made_policy(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
    name = _chosen(ctx, values, SENDING_CAPABILITIES)
    listed = connections.set_up(ctx.db, ctx.tenant_id)
    # a row kept by this name becomes the row of the chosen connection
    row = sending.policy_made(ctx.db, ctx.tenant_id, name)
    row.connection_id = listed[name]
    return row.id


def _connection_said(db: Any, scope: Any, ids: Any, viewer: object) -> dict[UUID, str]:
    listed = connections.set_up(db, scope.tenant_id)
    rows = db.scalars(
        select(SendPolicy).where(
            SendPolicy.tenant_id == scope.tenant_id, SendPolicy.id.in_(ids)
        )
    )
    return {
        row.id: (
            connections.SET_UP
            if connections.of_row(row, listed)
            else connections.NOT_FOUND
        )
        for row in rows
    }


def _sends(mode: str) -> Any:
    def command(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        _policy_of(ctx, record_id).mode = mode

    return command


def _writer(only: bool) -> Any:
    def command(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        _policy_of(ctx, record_id).only_writer = only

    return command


_UNPAID_SEEN: Final = acts.word(
    "refused.unpaid_list",
    "{count} would be switched off: {logins}. Give that number to allow it",
)


def _allow_unpaid(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Shows who and how many first; turned on only when the number is given."""
    row = _policy_of(ctx, record_id)
    logins = sending.unpaid_logins(ctx.db, ctx.tenant_id, row.connection)
    if str(values.get("number") or "").strip() != str(len(logins)):
        said = {"count": len(logins), "logins": ", ".join(logins[:50])}
        raise FieldErrors({"number": FieldError(_UNPAID_SEEN, said)})
    row.unpaid_off = True
    row.unpaid_since = sending.database_now(ctx.db)


def _refuse_unpaid(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    _policy_of(ctx, record_id).unpaid_off = False


def _start_again(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    sending.restart(ctx.db, _policy_of(ctx, record_id))


def _stop_all(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    sending.stop_all(ctx.db, _policy_of(ctx, record_id).tenant_id)


_NOT_STOPPED: Final = acts.word("refused.not_stopped", "Sending isn't stopped here")


def _only_back(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    if not sending.only_back(ctx.db, _policy_of(ctx, record_id)):
        raise ActionRefused(_NOT_STOPPED)


_SENT_TO: Final = acts.word(
    "refused.sent_to",
    "Logins here are held as ours: choose Only put back on",
)


def _nothing(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = _policy_of(ctx, record_id)
    if sending.sent_to(ctx.db, row.tenant_id, row.connection):
        raise ActionRefused(_SENT_TO)
    row.mode = sending.NOTHING


def _sending_action(code: str, label: str, said: str, command: Any, **more: Any) -> Any:
    return record_kind.action(
        code,
        acts.word(f"action.{code}", label),
        SEND,
        command,
        confirm=acts.word(f"confirm.{code}", said),
        **more,
    )


_MOVES_OFF: Final = acts.word(
    "refused.moves_off", "Moving logins is switched off in the settings"
)


def _unfinished_move(scope: Any, value: str) -> Any:
    return select(DeviceAccess.id).where(
        DeviceAccess.tenant_id == scope.tenant_id,
        DeviceAccess.moved_from.is_not(None),
    )


def _same_name_twice(scope: Any, value: str) -> Any:
    """Records whose names differ only in capitals: for a person to sort out."""
    name = func.upper(func.trim(DeviceAccess.device_ref))
    twice = (
        select(name)
        .where(DeviceAccess.tenant_id == scope.tenant_id)
        .group_by(name)
        .having(func.count() > 1)
    )
    return select(DeviceAccess.id).where(
        DeviceAccess.tenant_id == scope.tenant_id, name.in_(twice)
    )


def _move_unsent(scope: Any, value: str) -> Any:
    """Moving, with sending off on both servers: nothing goes to either."""
    sending_on = select(SendPolicy.connection).where(
        SendPolicy.tenant_id == scope.tenant_id, SendPolicy.mode != sending.NOTHING
    )
    return select(DeviceAccess.id).where(
        DeviceAccess.tenant_id == scope.tenant_id,
        DeviceAccess.moved_from.is_not(None),
        DeviceAccess.moved_from.not_in(sending_on),
        DeviceAccess.connection.not_in(sending_on),
    )


_ROUTERS: Final = acts.word(
    "refused.move_routers",
    "The new sign-in server doesn't list every router of the old one, or the "
    "lists aren't read yet. Point the routers at it first.",
)


def _move_logins(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    if not desired.moves_on(ctx.db, ctx.tenant_id):
        raise ActionRefused(_MOVES_OFF)
    if desired.move_waits(ctx.db, ctx.tenant_id, ctx.now):
        raise ActionRefused(_ROUTERS)
    desired.move_logins(ctx.db, ctx.tenant_id, ctx.now)


_NO_MOVE: Final = acts.word(
    "refused.move_all",
    "Moving is switched off, this is not the server of new logins, routers are "
    "not listed, a move is under way or no login is elsewhere.",
)


def _move_all(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    try:
        desired.start_move(
            ctx.db,
            ctx.tenant_id,
            to=_connection_of(ctx, record_id),
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
    except desired.DeviceError:
        raise ActionRefused(_NO_MOVE) from None


def _move_all_shows(ctx: ListContext, record_id: Any) -> list[tuple[Any, str]]:
    spec = settings.CHANGES_PER_RUN
    group = int(resolve_value(ctx.db, spec.domain, spec.key, tenant_id=ctx.tenant_id))
    left = len(desired.logins_elsewhere(ctx.db, ctx.tenant_id))
    here, moving = desired.logins_staying(
        ctx.db, ctx.tenant_id, _connection_of(ctx, UUID(str(record_id)))
    )
    return [
        (acts.word("shown.logins", "Logins"), str(left)),
        (acts.word("shown.already_here", "Stay, already on this server"), str(here)),
        (
            acts.word("shown.already_moving", "Already moving, not taken again"),
            str(moving),
        ),
        (acts.word("shown.group", "In groups of"), str(group)),
        (
            acts.word("shown.runs", "Runs of a minute, at least"),
            str(-(-left // group)),
        ),
        *_move_shows(ctx, record_id),
    ]


def _move_counts(ctx: ListContext, record_id: UUID) -> Mapping[str, int]:
    return {"left": len(desired.logins_elsewhere(ctx.db, ctx.tenant_id))}


def _move_shows(ctx: ListContext, record_id: Any) -> list[tuple[Any, str]]:
    why = desired.move_waits(ctx.db, ctx.tenant_id, ctx.now)
    return [(acts.word("shown.move_waits", "Not now"), why)] if why else []


def _connection_of(ctx: ListContext, record_id: UUID) -> str:
    row = ctx.db.get(SendPolicy, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(acts.CANNOT)
    return row.connection


def _replaced_shows(
    ctx: ListContext, record_id: Any, *, moving_away: bool = True
) -> list[tuple[Any, str]]:
    logins, runs = desired.replaced_count(
        ctx.db,
        ctx.tenant_id,
        _connection_of(ctx, UUID(str(record_id))),
        moving_away=moving_away,
    )
    return [
        (acts.word("shown.logins", "Logins"), str(logins)),
        (acts.word("shown.runs", "Runs of a minute, at least"), str(runs)),
    ]


def _again_shows(ctx: ListContext, record_id: Any) -> list[tuple[Any, str]]:
    return _replaced_shows(ctx, record_id, moving_away=False)


def _send_again(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    desired.send_again(ctx.db, ctx.tenant_id, _connection_of(ctx, record_id), carrier())


def _server_gone(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    try:
        desired.server_gone(
            ctx.db, ctx.tenant_id, _connection_of(ctx, record_id), carrier()
        )
    except desired.DeviceError:
        raise ActionRefused(_NO_OTHER_SERVER) from None
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=str(ctx.actor_id),
        action="network_control.sending.server_gone",
        entity_type="network_control.sending",
        entity_id=str(record_id),
        details={"why": values["why"]},
    )


_NO_OTHER_SERVER: Final = acts.word(
    "refused.no_other_server", "Choose another server for new logins first."
)


def _nonpayers(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """The company's choice. Those on the message page are moved by the run, a
    few at a time."""
    spec = settings.NONPAYMENT_FORM
    write_owned(
        ctx.db,
        spec,
        values["choice"],
        command=spec.owned_by,
        scope=SettingScope.tenant(ctx.tenant_id),
        changed_by=SettingChangeContext(actor_party_id=UUID(ctx.actor_id)),
        reason="what non-payers get, chosen on sending to equipment",
    )


_NOT_SET_UP: Final = acts.word(
    "refused.not_set_up", "No connection of this row is set up: choose one"
)


_MOVE_UNDER_WAY: Final = acts.word(
    "refused.move_under_way",
    "Logins are being moved: stop the move or wait until it is done",
)


def _new_logins_shows(ctx: ListContext, record_id: Any) -> list[tuple[Any, str]]:
    row = _policy_of(ctx, UUID(str(record_id)))
    spec = settings.LOGIN_CONNECTION
    now = str(resolve_value(ctx.db, spec.domain, spec.key, tenant_id=ctx.tenant_id))
    return [
        (acts.word("shown.new_logins_from", "New logins go to"), now or "nowhere"),
        (acts.word("shown.new_logins_to", "From now on"), row.connection),
        (acts.word("shown.sends", "This connection is sent"), row.mode),
    ]


def _new_logins(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """New logins go to this connection from now on. Nobody is moved by it."""
    row = _policy_of(ctx, record_id)
    # each group of a move reads the setting: the rest would go elsewhere
    if desired.running_move(ctx.db, ctx.tenant_id) is not None:
        raise ActionRefused(_MOVE_UNDER_WAY)
    if connections.of_row(row, connections.set_up(ctx.db, ctx.tenant_id)) is None:
        raise ActionRefused(_NOT_SET_UP)
    spec = settings.LOGIN_CONNECTION
    write_owned(
        ctx.db,
        spec,
        row.connection,
        command=spec.owned_by,
        scope=SettingScope.tenant(ctx.tenant_id),
        changed_by=SettingChangeContext(actor_party_id=UUID(ctx.actor_id)),
        reason="chosen on sending to equipment",
    )


_SENDING_ACTIONS: Final = (
    record_kind.action(
        "new_logins",
        acts.word("action.new_logins", "New logins go here"),
        # the right that changes the other network settings
        "network_control.device_change.approve",
        _new_logins,
        refusals=(_NOT_SET_UP, _MOVE_UNDER_WAY),
        shows=_new_logins_shows,
        confirm=acts.word(
            "confirm.new_logins",
            "Send new logins to this server? Those on another server stay there "
            "until they are moved.",
        ),
    ),
    record_kind.action(
        "new_server",
        acts.word("action.new_server", "This server is new: send everything again"),
        "network_control.device_change.approve",
        _send_again,
        refusals=(acts.CANNOT,),
        shows=_again_shows,
        confirm=acts.word(
            "confirm.new_server",
            "Plan every login for this server again, a few at a time?",
        ),
    ),
    record_kind.action(
        "server_gone",
        acts.word("action.server_gone", "The old server is gone"),
        SEND,
        _server_gone,
        ask=(_WHY,),
        refusals=(acts.CANNOT, _NO_OTHER_SERVER),
        shows=_replaced_shows,
        confirm=acts.word(
            "confirm.server_gone",
            "Stop waiting for this server? If it comes back, it still lets these "
            "customers in.",
        ),
    ),
    record_kind.action(
        "move_logins",
        acts.word("action.move_logins", "Move logins here"),
        "network_control.device_change.approve",
        _move_logins,
        refusals=(_MOVES_OFF, _ROUTERS),
        confirm=acts.word("confirm.move_logins", "Move the next logins?"),
        counted=acts.word(
            "counted.move_logins",
            "{left} logins are on another sign-in server than new ones. One step "
            "is moved now. The routers must ask the new server first.",
        ),
        counts=_move_counts,
        shows=_move_shows,
    ),
    record_kind.action(
        "move_all",
        acts.word("action.move_all", "Move every login here"),
        "network_control.device_change.approve",
        _move_all,
        refusals=(_NO_MOVE, acts.CANNOT),
        shows=_move_all_shows,
        confirm=acts.word(
            "confirm.move_all",
            "Move every login to this server, a group at each run, until done? "
            "The old server keeps each login until this one has it.",
        ),
    ),
    record_kind.action(
        "nonpayers",
        acts.word("action.nonpayers", "What non-payers get"),
        # the right that changes the other network settings
        "network_control.device_change.approve",
        _nonpayers,
        ask=(
            ActionField(
                "choice",
                acts.word("ask.nonpayers", "A switch-off for non-payment"),
                "select",
                True,
                options=(
                    ("refuse", acts.word("choice.refuse", "Refused")),
                    ("message_page", acts.word("choice.page", "Message page")),
                    ("remove", acts.word("choice.remove", "Removed")),
                ),
            ),
        ),
        confirm=acts.word("confirm.nonpayers", "Change it for the whole company?"),
        counted=acts.word(
            "counted.nonpayers",
            "{on_page} customers are on the message page and move if the new "
            "choice is another one",
        ),
        counts=lambda ctx, record: {
            "on_page": desired.on_message_page(ctx.db, ctx.tenant_id)
        },
    ),
    _sending_action(
        "send_nothing",
        "Send nothing",
        "Send nothing here?",
        _nothing,
        refusals=(_SENT_TO,),
    ),
    _sending_action(
        "send_back",
        "Only put back on",
        "Only put customers back on?",
        _sends("back"),
    ),
    _sending_action(
        "send_chosen", "Send the chosen ones", "Send the chosen?", _sends("chosen")
    ),
    _sending_action("send_all", "Send to all", "Send to all of them?", _sends("all")),
    _sending_action(
        "stop_all",
        "Stop all sending",
        "Stop every server and device?",
        _stop_all,
    ),
    _sending_action(
        "only_writer",
        "Starter alone writes this server",
        "No other program writes it?",
        _writer(True),
    ),
    _sending_action(
        "shared_writer",
        "Another program writes this server",
        "Send only logins taken over?",
        _writer(False),
    ),
    _sending_action(
        "allow_unpaid",
        "Let non-payment switch off",
        "Allow it?",
        _allow_unpaid,
        ask=(
            ActionField(
                "number", acts.word("ask.unpaid_number", "How many"), required=False
            ),
        ),
        refusals=(_UNPAID_SEEN,),
    ),
    _sending_action(
        "refuse_unpaid",
        "Stop non-payment switching off",
        "Stop it?",
        _refuse_unpaid,
    ),
    _sending_action("send_again", "Start again", "Start sending again?", _start_again),
    _sending_action(
        "only_back",
        "Only put customers back on",
        "Send only those who are to be on again?",
        _only_back,
        refusals=(_NOT_STOPPED,),
    ),
)

_CANNOT_SEND: Final = acts.word(
    "refused.send", "This can't be chosen, taken over or given back now"
)


def _send_choice(chosen: bool) -> Any:
    def command(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        row = ctx.db.get(DeviceAccess, record_id)
        if row is None or row.tenant_id != ctx.tenant_id:
            raise ConflictError("not found")
        row.send_chosen = chosen

    return command


def _open_olt(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _send_choice(True)(ctx, record_id, values)


def _choose_login(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(DeviceAccess, record_id)
    if row is not None and kinds.of(row.device_type).olt:
        raise ActionRefused(_SAY_WHO_WRITES)
    _send_choice(True)(ctx, record_id, values)


_SAY_WHO_WRITES: Final = acts.word(
    "refused.olt_writer", "An OLT is opened by saying Starter alone writes it"
)


def _give_back(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    try:
        desired.give_back(
            ctx.db, tenant_id=ctx.tenant_id, access_id=record_id, now=ctx.now
        )
    except (desired.DeviceError, SectionError):
        raise ActionRefused(_CANNOT_SEND) from None


def _take_over(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    try:
        desired.take_over(
            ctx.db, tenant_id=ctx.tenant_id, access_id=record_id, now=ctx.now
        )
    except (desired.DeviceError, SectionError):
        raise ActionRefused(_CANNOT_SEND) from None


_LOGIN_ACTIONS: Final = (
    _sending_action(
        "choose_login",
        "Choose for sending",
        "Send to this one?",
        _choose_login,
        refusals=(_CANNOT_SEND, _SAY_WHO_WRITES),
    ),
    _sending_action(
        "open_olt",
        "Starter alone writes this OLT",
        "No other program writes it?",
        _open_olt,
        refusals=(_CANNOT_SEND,),
        applies_to=lambda row: kinds.of(row["device_type"]).olt,
        unavailable=acts.CANNOT,
    ),
    _sending_action(
        "unchoose_login",
        "Stop choosing",
        "Send it no more?",
        _send_choice(False),
        refusals=(_CANNOT_SEND,),
    ),
    _sending_action(
        "take_over",
        "Take over",
        "Adopt what the server holds?",
        _take_over,
        refusals=(_CANNOT_SEND,),
    ),
    _sending_action(
        "give_back",
        "Give back",
        "Return it to the other program?",
        _give_back,
        refusals=(_CANNOT_SEND,),
    ),
)


#: A device type, the question that shows a connection reaches such a device,
#: and its word.
_TYPES: Final = (
    ("routeros", "router.system.read.v1", "Router"),
    ("olt", "olt.ont.discovered.v1", "OLT"),
    ("acs", "acs.device.find.v1", "Behind an ACS"),
    ("snmp", "device.snmp.read.v1", "SNMP"),
)


def _reached_as(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    """Only the types a connection reaches."""
    held = carrier()
    if held is None:
        return ()
    served = held.served(ctx.db, ctx.tenant_id)
    return tuple((code, label) for code, asks, label in _TYPES if asks in served)


#: A login is reached through the sign-in server, not through a device's own.
_LOGINS_THROUGH: Final = "network.access_projection.v2"
_DEVICE_CAPABILITIES: Final = tuple(asks for _, asks, _ in _TYPES)
#: A device server's preset reads values of its devices and changes them.
_PRESET_CAPABILITIES: Final = ("acs.parameter.read.v1", "acs.device.change.v1")

_NOT_OFFERED: Final = acts.word(
    "refused.connection", "Choose a connection that is set up and reaches this"
)


def _connection_box(
    capabilities: tuple[str, ...],
    label: LocalizedText | None = None,
    *,
    every: bool = False,
    on_form: bool = True,
) -> ActionField:
    """The one box every place chooses a connection by. ``on_form``: it fills
    the column of a form; an action's own question fills none."""
    return ActionField(
        "chosen",
        label or acts.word("field.chosen_connection", "Connection"),
        kind="select",
        options=lambda ctx: connections.offered(
            ctx.db, ctx.tenant_id, capabilities, every=every
        ),
        required=True,
        fills="connection" if on_form else "",
    )


def _reaching(device_type: str) -> tuple[str, ...]:
    return tuple(asks for code, asks, _ in _TYPES if code == device_type) or (
        _LOGINS_THROUGH,
    )


def _chosen(
    ctx: ListContext,
    values: Mapping[str, Any],
    capabilities: tuple[str, ...],
    *,
    every: bool = False,
) -> str:
    """The name chosen, if it is one that is offered."""
    name = str(values.get("chosen") or "")
    listed = connections.set_up(ctx.db, ctx.tenant_id, capabilities, every=every)
    if name not in listed:
        raise FieldErrors({"chosen": FieldError(_NOT_OFFERED)})
    return name


def _attach(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    return desired.attach(
        ctx.db,
        tenant_id=ctx.tenant_id,
        device_ref=values["device_ref"],
        device_type=values["reached_as"],
        connection=_chosen(ctx, values, _reaching(values["reached_as"])),
        address=values.get("address"),
        remote_ref=values.get("remote_ref"),
    )


def _move(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    desired.move(ctx.db, tenant_id=ctx.tenant_id, access_id=record_id, changes=values)


def _make_secret(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    return desired.add_secret(
        ctx.db,
        tenant_id=ctx.tenant_id,
        access_id=values["access_id"],
        path=values["path"],
        secret_id=record_id,
    )


def _parsed(said: object) -> dict[str, Any]:
    try:
        held = json.loads(str(said))
    except ValueError:
        raise SectionError("the wish can't be read") from None
    if not isinstance(held, dict):
        raise SectionError("the wish can't be read")
    return held


def _wish(ctx: ListContext, section_id: UUID | None, **said: Any) -> UUID:
    part = section_of(said["section"])
    if part.writer == "remote_access":
        raise desired.DeviceError("access from outside is asked on its own page")
    return desired.set_wanted(
        ctx.db,
        tenant_id=ctx.tenant_id,
        writer=part.writer,
        actor_ref=ctx.actor_id,
        now=ctx.now,
        **said,
    )


def _make_section(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    return _wish(
        ctx,
        None,
        access_id=values["access_id"],
        section=values["section"],
        wanted=_parsed(values["wanted"]),
    )


def _change_section(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    row = ctx.db.scalar(
        select(DeviceSection).where(
            DeviceSection.tenant_id == ctx.tenant_id, DeviceSection.id == record_id
        )
    )
    if row is None:
        raise desired.DeviceError("record not found")
    wished = values.get("wanted")
    if wished and _parsed(wished) != json.loads(row.wanted):
        _wish(
            ctx,
            record_id,
            access_id=row.access_id,
            section=row.section,
            wanted=_parsed(wished),
        )
    elif values.get("look_asked"):
        desired.ask_look(ctx.db, tenant_id=ctx.tenant_id, section_id=record_id)


def _plan(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    return desired.plan_change(
        ctx.db,
        tenant_id=ctx.tenant_id,
        section_id=values["section_id"],
        requested_by=ctx.actor_id,
        now=ctx.now,
        change_id=record_id,
    )


def _group(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    return desired.start_rollout(
        ctx.db,
        tenant_id=ctx.tenant_id,
        name=values["name"],
        section=values["section"],
        requested_by=ctx.actor_id,
        now=ctx.now,
        rollout_id=record_id,
    )


def _rename(model: type, field: str) -> Any:
    """Its wording only; what is sent and its status are never typed."""

    def change(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        desired.rename(
            ctx.db,
            tenant_id=ctx.tenant_id,
            model=model,
            record_id=record_id,
            field=field,
            value=str(values.get(field) or ""),
        )

    return change


def _compare(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    configs.compare(ctx, carrier(), record_id, values["other"])


def _of(model: type, column: str, name: str, record: str, said: str) -> dict:
    """The list narrowed to one record's: what a related list asks for."""

    def ids(scope: Any, value: str) -> Any:
        return select(model.id).where(
            model.tenant_id == scope.tenant_id,
            getattr(model, column) == UUID(value),
        )

    return {
        "saved_filters": (among(name, ids),),
        "filter_words": (
            FilterSpec(
                name, acts.word(f"filter.{name}", said), common=False, record=record
            ),
        ),
    }


def _text_file(name: str, body: bytes) -> GivenFile:
    return GivenFile(name, "text/plain; charset=utf-8", body)


def _take_raw(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    said = str(values.get("said") or "")
    give(
        "take_raw",
        lambda: _text_file(
            "configuration.txt", configs.raw(ctx, carrier(), record_id, said)
        ),
    )


def _take_original(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    said = str(values.get("said") or "")
    give(
        "take_original",
        lambda: _text_file(
            "configuration-original.txt",
            configs.raw(ctx, carrier(), record_id, said, original=True),
        ),
    )


def _make_firmware(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    sha = str(values["sha256"]).strip().lower()
    if len(sha) != 64 or set(sha) - set("0123456789abcdef"):
        raise ActionRefused(acts.NO_FIRMWARE)
    ctx.db.add(
        DeviceFirmware(
            id=record_id,
            tenant_id=ctx.tenant_id,
            name=values["name"].strip(),
            file_name=values["file_name"].strip(),
            sha256=sha,
            version=values["version"].strip(),
            version_path=values["version_path"].strip(),
        )
    )
    ctx.db.flush()
    return record_id


def _make_profile(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    ctx.db.add(
        OltProfile(
            id=record_id,
            tenant_id=ctx.tenant_id,
            name=values["name"].strip(),
            **{name: int(values[name]) for name in OLT_WISH},
        )
    )
    ctx.db.flush()
    return record_id


def _change_profile(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    held = ctx.db.get(OltProfile, record_id)
    if held is None or held.tenant_id != ctx.tenant_id:
        raise ActionRefused(acts.NO_PROFILE)
    held.name = values.get("name", held.name)
    held.line_profile = values.get("line_profile", held.line_profile)
    held.service_profile = values.get("service_profile", held.service_profile)
    held.vlan = values.get("vlan", held.vlan)
    held.user_vlan = values.get("user_vlan", held.user_vlan)
    held.traffic_profile = values.get("traffic_profile", held.traffic_profile)
    ctx.db.flush()


def _make_preset(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    path = str(values.get("match_path") or "").strip()
    value = str(values.get("match_value") or "").strip()
    try:
        wanted = _parsed(values["parameters"])
        presets.check_values(wanted)
    except SectionError:
        raise ActionRefused(acts.NO_PRESET) from None
    if bool(path) != bool(value):
        raise ActionRefused(acts.NO_PRESET)
    connection = _chosen(ctx, values, _PRESET_CAPABILITIES, every=True)
    ctx.db.add(
        DevicePreset(
            id=record_id,
            tenant_id=ctx.tenant_id,
            name=values["name"].strip(),
            connection=connection,
            match_path=path or None,
            match_value=value or None,
            parameters=json.dumps(wanted, sort_keys=True),
        )
    )
    ctx.db.flush()
    return record_id


def _wish_from_profile(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """The place on an OLT and the serial, with a named set of profiles."""
    held = ctx.db.get(OltProfile, UUID(str(values["profile"])))
    if held is None or held.tenant_id != ctx.tenant_id or held.retired_on:
        raise ActionRefused(acts.NO_PROFILE)
    try:
        _wish(
            ctx,
            None,
            access_id=record_id,
            section=f"olt_ont:{values['port'].strip()}:{values['number'].strip()}",
            wanted={
                "serial": values["serial"].strip().upper(),
                **{name: getattr(held, name) for name in OLT_WISH},
            },
        )
    except ValueError:
        raise ActionRefused(acts.NO_PROFILE) from None


def _take_homes(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(DeviceRestart, record_id)
    if row is None or row.tenant_id != ctx.tenant_id or not row.homes:
        raise ActionRefused(configs.GONE)
    body = row.homes.encode()
    give("take_homes", lambda: _text_file("connected-devices.txt", body))


CONFIG_COPY: Final = resource(
    ConfigCopy,
    **_of(ConfigCopy, "access_id", "of_device", "device_access", "Device"),
    changes=False,
    actions=(
        record_kind.action(
            "compare",
            acts.word("action.compare", "Compare with another"),
            "network_control.config_copy.read",
            _compare,
            ask=(
                ActionField(
                    "other",
                    acts.word("ask.other_configuration", "The other configuration"),
                    kind="record",
                    record="config_copy",
                    required=True,
                ),
            ),
            refusals=(configs.GONE, configs.OTHER_DEVICE),
        ),
        record_kind.action(
            "take_raw",
            acts.word("action.take_raw", "Take it away"),
            configs.DOWNLOAD,
            _take_raw,
            confirm=acts.word("confirm.take_raw", "Take it, secrets blanked?"),
            ask=(
                ActionField(
                    "said",
                    acts.word("ask.raw_reason", "Why it is needed"),
                    required=True,
                    max_length=500,
                ),
            ),
            refusals=(configs.GONE, configs.NOT_ALLOWED),
        ),
        record_kind.action(
            "take_original",
            acts.word("action.take_original", "Take the original"),
            configs.ORIGINAL,
            _take_original,
            confirm=acts.word(
                "confirm.take_original", "Take it with its passwords and keys?"
            ),
            ask=(
                ActionField(
                    "said",
                    acts.word("ask.raw_reason", "Why it is needed"),
                    required=True,
                    max_length=500,
                ),
            ),
            refusals=(configs.GONE, configs.NOT_ALLOWED),
        ),
    ),
)
CONFIG_LINE: Final = resource(
    ConfigLine,
    changes=False,
    **_of(ConfigLine, "copy_id", "of_configuration", "config_copy", "Configuration"),
)
CONFIG_COMPARISON: Final = resource(
    ConfigComparison,
    changes=False,
    **_of(
        ConfigComparison,
        "newer_id",
        "of_configuration",
        "config_copy",
        "Configuration",
    ),
)
CONFIG_COMPARISON_LINE: Final = resource(
    ConfigComparisonLine,
    changes=False,
    **_of(
        ConfigComparisonLine,
        "comparison_id",
        "of_comparison",
        "config_comparison",
        "Comparison",
    ),
)
CONFIG_DOWNLOAD: Final = resource(
    ConfigDownload,
    changes=False,
    **_of(ConfigDownload, "access_id", "of_device", "device_access", "Device"),
)
_FLEET_ACTIONS: Final = (
    record_kind.action(
        "load_firmware",
        acts.word("action.load_firmware", "Load firmware"),
        acts.FIRMWARE,
        acts.load_firmware,
        ask=(
            ActionField(
                "firmware",
                acts.word("ask.firmware", "Firmware"),
                kind="record",
                record="device_firmware",
                required=True,
            ),
            _WHY,
        ),
        refusals=(acts.CANNOT, acts.NO_FIRMWARE),
        confirm=acts.word("confirm.load_firmware", "Load it? The device restarts."),
        bulk=True,
    ),
    record_kind.action(
        "wish_from_profile",
        acts.word("action.wish_from_profile", "Wish a device from profiles"),
        "network_control.device_section.change",
        _wish_from_profile,
        ask=(
            ActionField(
                "profile",
                acts.word("ask.profile", "Profile set"),
                kind="record",
                record="olt_profile",
                required=True,
            ),
            ActionField(
                "port",
                acts.word("ask.olt_port", "Frame/slot/port"),
                required=True,
                max_length=12,
            ),
            ActionField(
                "number",
                acts.word("ask.olt_number", "Number on the port"),
                required=True,
                max_length=3,
            ),
            ActionField(
                "serial",
                acts.word("ask.serial", "Serial number"),
                required=True,
                max_length=16,
            ),
        ),
        refusals=(acts.NO_PROFILE,),
        confirm=acts.word("confirm.wish_from_profile", "Wish it there?"),
    ),
)


def _access_said(db: Any, scope: Any, ids: Any, viewer: object) -> dict[UUID, str]:
    rows = list(
        db.scalars(
            select(DeviceAccess).where(
                DeviceAccess.tenant_id == scope.tenant_id, DeviceAccess.id.in_(ids)
            )
        )
    )
    listed = {
        kind: connections.set_up(db, scope.tenant_id, _reaching(kind))
        for kind in {row.device_type for row in rows}
    }
    return {
        row.id: connections.said(row.connection, listed[row.device_type])
        for row in rows
    }


def _access_connection(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    row = ctx.db.get(DeviceAccess, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(acts.CANNOT)
    # being cleared: it is finished over the connection it began on
    if row.custody is Custody.CLEARING:
        raise ActionRefused(acts.CANNOT)
    name = _chosen(ctx, values, _reaching(row.device_type))
    try:
        desired.move(
            ctx.db,
            tenant_id=ctx.tenant_id,
            access_id=record_id,
            changes={"connection": name},
        )
    except desired.DeviceError:
        raise ActionRefused(acts.CANNOT) from None


_CHOOSE_CONNECTION: Final = record_kind.action(
    "choose_connection",
    acts.word("action.choose_connection", "Choose the connection"),
    "network_control.device_access.change",
    _access_connection,
    ask=(_connection_box((*_DEVICE_CAPABILITIES, _LOGINS_THROUGH), on_form=False),),
    refusals=(acts.CANNOT, _NOT_OFFERED),
)


DEVICE_ACCESS: Final = resource(
    DeviceAccess,
    create=_attach,
    ask=(
        ActionField(
            "reached_as",
            acts.word("field.reached_as", "Type"),
            kind="select",
            options=_reached_as,
            required=True,
            fills="device_type",
        ),
        _connection_box(_DEVICE_CAPABILITIES),
    ),
    change=_move,
    actions=(*_ACTIONS, *_LOGIN_ACTIONS, *_FLEET_ACTIONS, _CHOOSE_CONNECTION),
    # who a person has to look at while a move is not finished
    saved_filters=(
        among("unfinished_move", _unfinished_move),
        among("same_name_twice", _same_name_twice),
        among("move_unsent", _move_unsent),
        among("values_held", own_values.held_ids),
    ),
    filter_words=(
        FilterSpec(
            "same_name_twice",
            acts.word("filter.same_name_twice", "Same name twice"),
            options=(("yes", acts.word("filter.same_name_twice.yes", "Yes")),),
        ),
        FilterSpec(
            "unfinished_move",
            acts.word("filter.unfinished_move", "Move not finished"),
            options=(("yes", acts.word("filter.unfinished_move.yes", "Yes")),),
        ),
        FilterSpec(
            "values_held",
            acts.word("filter.values_held", "Customer's change not sent"),
            options=(("yes", acts.word("filter.values_held.yes", "Yes")),),
        ),
        FilterSpec(
            "move_unsent",
            acts.word("filter.move_unsent", "Move waits, sending off on both"),
            options=(("yes", acts.word("filter.move_unsent.yes", "Yes")),),
        ),
    ),
    own_secrets={name: own_values.own_secret(name) for name in own_values.FIELDS},
    computed=(
        computed("home_addresses", "Home network", desired.lan_outside),
        computed("customer_changes", "Customer's own changes", own_values.state_column),
        computed("set_up", "Connection set up", _access_said),
    ),
    asks_rights=rights_where_installed(acts.NAMES),
)
DEVICE_RESTART: Final = resource(
    DeviceRestart,
    changes=False,
    actions=(
        record_kind.action(
            "take_homes",
            acts.word("action.take_homes", "Take the list of devices"),
            acts.HOMES,
            _take_homes,
            confirm=acts.word("confirm.take_homes", "Take the list?"),
            refusals=(configs.GONE,),
            applies_to=lambda row: row["what"] == checks.CONNECTED,
            unavailable=acts.CANNOT,
        ),
    ),
)
DEVICE_FIRMWARE: Final = resource(DeviceFirmware, create=_make_firmware)


def _peer_values(values: Mapping[str, Any]) -> dict[str, Any]:
    try:
        return peers.checked(values)
    except desired.DeviceError as exc:
        raise ConflictError(str(exc)) from None


def _make_peer(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    ctx.db.add(
        WireguardPeer(id=record_id, tenant_id=ctx.tenant_id, **_peer_values(values))
    )
    ctx.db.flush()
    return record_id


def _change_peer(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    held = peers.peer_of(ctx.db, ctx.tenant_id, record_id)
    # changing a peer on the router, or on its way back, plans a change of it
    if held.state in _PEER_WISHED and not ctx.can(
        "network_control.device_section.change"
    ):
        raise ConflictError(_NOT_ON_ROUTERS)
    for name, value in _peer_values(values).items():
        setattr(held, name, value)
    ctx.db.flush()
    # a peer on the router is wished anew from what it says now: a changed key
    # is written over the old one, in place
    if held.state in _PEER_WISHED:
        _tell_router(peers.changed, ctx, record_id)


_PEER_WISHED: Final = ("on", "rekey", "back")


def _tell_router(how: Any, ctx: ListContext, record_id: UUID) -> None:
    try:
        how(
            ctx.db,
            tenant_id=ctx.tenant_id,
            peer_id=record_id,
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
    except (desired.DeviceError, SectionError):
        raise ActionRefused(_NO_PEER) from None


def _wish_peer(on: bool) -> Any:
    def do(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        try:
            peers.wish(
                ctx.db,
                tenant_id=ctx.tenant_id,
                peer_id=record_id,
                on=on,
                actor_ref=ctx.actor_id,
                now=ctx.now,
            )
        except (desired.DeviceError, SectionError):
            raise ActionRefused(_NO_PEER) from None

    return do


_NOT_ON_ROUTERS: Final = "Changing a peer on a router asks to change its settings."


def _peer_key_set(ctx: ListContext, record_id: UUID, name: str) -> None:
    """A shared key set on a peer on its router is written in place. Only a
    cleared one can't be: the old row goes first."""
    held = peers.peer_of(ctx.db, ctx.tenant_id, record_id)
    if held.state not in _PEER_WISHED:
        return
    if not ctx.can("network_control.device_section.change"):
        raise ActionRefused(_NO_PEER)
    cleared = held.preshared_key_secret_sealed is None
    _tell_router(peers.rekey if cleared else peers.key_set, ctx, record_id)


_NO_PEER: Final = acts.word(
    "refused.peer",
    "It can't be put on this router: check the router, its name and whether "
    "another setting already holds it.",
)


WIREGUARD_PEER: Final = resource(
    WireguardPeer,
    create=_make_peer,
    change=_change_peer,
    secret_written=_peer_key_set,
    computed=(computed("on_router", "On the router", peers.still_there),),
    actions=(
        record_kind.action(
            "wish_on",
            acts.word("action.peer_on", "Put on the router"),
            "network_control.device_section.change",
            _wish_peer(True),
            refusals=(_NO_PEER,),
            confirm=acts.word("confirm.peer_on", "Plan this peer for the router?"),
            # also the way to ask again after a refused or cancelled half
            applies_to=lambda row: row["state"] != "on",
        ),
        record_kind.action(
            "wish_off",
            acts.word("action.peer_off", "Take off the router"),
            "network_control.device_section.change",
            _wish_peer(False),
            refusals=(_NO_PEER,),
            confirm=acts.word("confirm.peer_off", "Plan its removal from the router?"),
            applies_to=lambda row: row["state"] in _PEER_WISHED,
        ),
    ),
)


def _make_sign_in_profile(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    ctx.db.add(SignInProfile(id=record_id, tenant_id=ctx.tenant_id, **values))
    ctx.db.flush()
    return record_id


def _change_sign_in_profile(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    held = ctx.db.get(SignInProfile, record_id)
    if held is None or held.tenant_id != ctx.tenant_id:
        raise ConflictError("record not found")
    for name, value in values.items():
        setattr(held, name, value)
    ctx.db.flush()


def _takes_effect(db: Any, scope: Any, ids: Any, viewer: object) -> dict[UUID, str]:
    return {one: "at each login's next change" for one in ids}


SIGN_IN_PROFILE: Final = resource(
    SignInProfile,
    create=_make_sign_in_profile,
    change=_change_sign_in_profile,
    computed=(computed("takes_effect", "Takes effect", _takes_effect),),
)


def _preset_said(db: Any, scope: Any, ids: Any, viewer: object) -> dict[UUID, str]:
    listed = connections.set_up(db, scope.tenant_id, _PRESET_CAPABILITIES, every=True)
    rows = db.scalars(
        select(DevicePreset).where(
            DevicePreset.tenant_id == scope.tenant_id, DevicePreset.id.in_(ids)
        )
    )
    return {row.id: connections.said(row.connection, listed) for row in rows}


def _preset_connection(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    name = _chosen(ctx, values, _PRESET_CAPABILITIES, every=True)
    try:
        presets.choose_connection(
            ctx.db, tenant_id=ctx.tenant_id, preset_id=record_id, connection=name
        )
    except ValueError:
        raise ActionRefused(acts.NO_PRESET) from None


_DEVICE_SERVER: Final = acts.word("field.device_server", "Device server connection")

DEVICE_PRESET: Final = resource(
    DevicePreset,
    create=_make_preset,
    ask=(_connection_box(_PRESET_CAPABILITIES, _DEVICE_SERVER, every=True),),
    changes=False,
    computed=(
        computed("set_up", "Connection set up", _preset_said),
        computed("matching", "Matching devices", presets.matching),
        computed("not_reached", "Not reached", presets.not_reached),
    ),
    actions=(
        record_kind.action(
            "find",
            acts.word("action.preset_find", "Find the devices"),
            "network_control.device_preset.change",
            acts.find_preset,
            confirm=acts.word(
                "confirm.preset_find", "Compare the devices? Nothing is sent."
            ),
            refusals=(acts.NO_PRESET,),
        ),
        record_kind.action(
            "apply",
            acts.word("action.preset_apply", "Apply to the matching devices"),
            acts.PRESET_SEND,
            acts.apply_preset,
            confirm=acts.word("confirm.preset_apply", "Change every matching device?"),
            refusals=(acts.NO_PRESET,),
        ),
        record_kind.action(
            "stop",
            acts.word("action.preset_stop", "Stop"),
            "network_control.device_preset.change",
            acts.stop_preset,
            confirm=acts.word("confirm.preset_stop", "Send nothing more?"),
            refusals=(acts.NO_PRESET,),
        ),
        record_kind.action(
            "choose_connection",
            acts.word("action.choose_connection", "Choose the connection"),
            "network_control.device_preset.change",
            _preset_connection,
            ask=(
                _connection_box(
                    _PRESET_CAPABILITIES, _DEVICE_SERVER, every=True, on_form=False
                ),
            ),
            confirm=acts.word(
                "confirm.preset_connection",
                "Use this connection and find its devices again? Nothing is sent.",
            ),
            refusals=(acts.NO_PRESET, _NOT_OFFERED),
        ),
        RETIRE_PRESET,
        BRING_BACK_PRESET,
    ),
)
DEVICE_PRESET_DEVICE: Final = resource(
    DevicePresetDevice,
    changes=False,
    **_of(DevicePresetDevice, "preset_id", "of_preset", "device_preset", "Preset"),
)
OLT_PROFILE: Final = resource(
    OltProfile,
    create=_make_profile,
    change=_change_profile,
    actions=(RETIRE_OLT_PROFILE, BRING_BACK_OLT_PROFILE),
)


def _secret_typed(ctx: ListContext, record_id: UUID, name: str) -> None:
    """A colleague typed the value anew: it is wanted again, and is theirs."""
    row = ctx.db.get(DeviceSecret, record_id)
    if row is not None and row.tenant_id == ctx.tenant_id:
        row.held_why = row.given_account = None
        ctx.db.flush()


DEVICE_SECRET: Final = resource(
    DeviceSecret,
    create=_make_secret,
    change=_rename(DeviceSecret, "path"),
    secret_written=_secret_typed,
)
DEVICE_SECTION: Final = resource(
    DeviceSection, create=_make_section, change=_change_section
)
DEVICE_CHANGE: Final = resource(
    DeviceChange, create=_plan, change=_rename(DeviceChange, "title")
)
DEVICE_ROLLOUT: Final = resource(
    DeviceRollout, create=_group, change=_rename(DeviceRollout, "name")
)

_SCOPE: Final = acts.word(
    "refused.scope", "Choose one login or one of the others, and give the reason"
)


def _page_targets(ctx: ListContext) -> list[tuple[str, str]]:
    return [
        (f"{scope}:{ref}", f"{scope}: {label}")
        for scope, ref, label in message_page.targets(ctx.db, ctx.tenant_id)
        if scope in message_page.answered()
    ]


def _page_rule(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(MessagePageRule, record_id)
    for name in ("allow", "grounds", "is_active"):
        if name in values:
            setattr(row, name, values[name])
    if not str(row.grounds or "").strip():
        raise FieldErrors({"grounds": FieldError(_SCOPE)})
    ctx.db.flush()


def _new_page_rule(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    login, other = values.get("login"), str(values.get("of") or "")
    grounds = str(values.get("grounds") or "").strip()
    if bool(login) == bool(other) or not grounds:
        raise FieldErrors({"grounds": FieldError(_SCOPE)})
    if login:
        access = ctx.db.get(DeviceAccess, UUID(str(login)))
        if (
            access is None
            or access.tenant_id != ctx.tenant_id
            or not kinds.of(access.device_type).sign_in
        ):
            raise FieldErrors({"grounds": FieldError(_SCOPE)})
        scope, ref = "service", access.device_ref.partition(":")[2]
    else:
        scope, _, ref = other.partition(":")
        if scope not in message_page.answered() or not ref:
            raise FieldErrors({"grounds": FieldError(_SCOPE)})
    ctx.db.add(
        MessagePageRule(
            id=record_id,
            tenant_id=ctx.tenant_id,
            scope=scope,
            target_ref=ref,
            allow=bool(values.get("allow")),
            grounds=grounds,
        )
    )
    ctx.db.flush()
    return record_id


PAGE_RULE: Final = resource(
    MessagePageRule,
    create=_new_page_rule,
    change=_page_rule,
    ask=(
        ActionField(
            "login",
            acts.word("ask.page_login", "One login"),
            "record",
            record="device_access",
        ),
        ActionField(
            "of",
            acts.word("ask.page_of", "Or a plan, group or place"),
            "select",
            options=_page_targets,
        ),
    ),
)

SENDING: Final = resource(
    SendPolicy,
    create=_made_policy,
    ask=(_connection_box(SENDING_CAPABILITIES),),
    computed=(computed("set_up", "Set up", _connection_said),),
    changes=False,
    actions=_SENDING_ACTIONS,
)


def _move_step(
    code: str,
    label: str,
    from_states: tuple[str, ...],
    to: str,
    warns: str,
    follows: tuple[str, ...] = (),
) -> Any:
    return action(
        code,
        label,
        right="network_control.device_change.approve",
        from_states=from_states,
        to=to,
        warns=warns,
        follows=follows,
        undone_by="can't be undone, because another step is pressed",
    )


def _arrived(code: str, label: str, state: str, to: str) -> Any:
    return action(
        code,
        label,
        right="network_control.device_change.approve",
        from_states=(state,),
        to=to,
        job_only=True,
        follows=("arrived",),
        undone_by="can't be undone, because the logins have arrived",
    )


existing(
    LoginMove,
    kind(
        "login_move",
        "Move of logins",
        # a right of its own: a kind's list takes its name from the read right
        read="network_control.login_move.read",
        change=SEND,
        lifecycle=steps(
            "state",
            start="moving",
            running=("moving", "stopped", "turning_back", "return_stopped"),
            actions=(
                _move_step(
                    "stop_move",
                    "Stop",
                    ("moving",),
                    "stopped",
                    "Stop moving? Logins already moved stay on the new server, and "
                    "the rest stay where they are.",
                    follows=("database_restored",),
                ),
                _move_step(
                    "resume_move",
                    "Go on",
                    ("stopped",),
                    "moving",
                    "Go on moving the logins to the new server?",
                ),
                _move_step(
                    "stop_return",
                    "Stop",
                    ("turning_back",),
                    "return_stopped",
                    "Stop turning back? Logins not yet back stay on the new server.",
                    follows=("database_restored",),
                ),
                _move_step(
                    "resume_return",
                    "Go on",
                    ("return_stopped",),
                    "turning_back",
                    "Go on turning back? Each login returns to the server it was "
                    "on before the move.",
                ),
                _move_step(
                    "turn_back",
                    "Turn back",
                    ("moving", "stopped", "done"),
                    "turning_back",
                    "Turn back? Every login this move took returns to the server "
                    "it was on before.",
                ),
                _arrived("finish_move", "Arrived", "moving", "done"),
                _arrived("finish_turn", "Back", "turning_back", "turned_back"),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="to_connection",
        plural="Moves of logins",
        ends=kept("What was moved where, and by whom."),
        never_from_file="It decides where logins are.",
    ),
    forms=True,
    to_connection=text("To server", 160, uses=_NAMED),
    state=choice("Status", LoginMoveState, uses=_PICKED),
    started_by=text("Started by", 200, uses=_PAGE),
    started_at=moment("Started", uses=_SHOWN | Use.SORT),
    ended_at=moment("Ended", uses=_SHOWN),
)


def _moves(db: Any, scope: Any, ids: Any) -> Any:
    return db.scalars(
        select(LoginMove).where(
            LoginMove.tenant_id == scope.tenant_id, LoginMove.id.in_(list(ids))
        )
    )


def _not_yet_there(db: Any, scope: Any, ids: Any, viewer: object) -> dict[UUID, int]:
    return {run.id: desired.not_yet_there(db, run) for run in _moves(db, scope, ids)}


def _waits_for(db: Any, scope: Any, ids: Any, viewer: object) -> dict[UUID, str]:
    now = datetime.now(UTC)
    return {
        run.id: desired.move_blocked(db, run, now) for run in _moves(db, scope, ids)
    }


LOGIN_MOVE: Final = resource(
    LoginMove,
    changes=False,
    computed=(
        computed(
            "not_yet_there",
            "Not yet there",
            _not_yet_there,
            type=ColumnType.INTEGER,
        ),
        computed("waits_for", "Waits for", _waits_for),
    ),
)

existing(
    AcsCallIn,
    kind(
        "call_in",
        "New on the management server",
        read="network_control.call_in.read",
        change=SEND,
        lifecycle=moved_by_facts(
            "state",
            "as the devices called in",
            start="unknown",
            moves={
                "unknown": ("sort_out", "waiting", "taken_in"),
                "sort_out": ("unknown", "waiting", "taken_in"),
                "waiting": ("unknown", "sort_out", "taken_in"),
            },
            movers={
                state: ("dotmac_network_control.call_ins:_match",)
                for state in ("unknown", "sort_out", "waiting", "taken_in")
            },
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="serial_number",
        plural="Devices new on the management server",
        ends=kept("When each device first called in."),
        never_from_file="A device says these itself.",
    ),
    forms=True,
    serial_number=text("Serial number", 128, uses=_NAMED),
    maker=text("Maker", 128, uses=_SHOWN),
    device_model=text("Model", 128, uses=_SHOWN),
    connection=text("Management server", 160, uses=_PICKED),
    state=choice("Status", CallInState, uses=_PICKED),
    registered_at=moment("First called in", uses=_SHOWN | Use.SORT),
)
_NOT_WAITING: Final = acts.word(
    "refused.take_in", "This one isn't waiting to be taken in"
)
_SAID_TWICE: Final = acts.word(
    "refused.said_twice",
    "Two devices on the management server say this serial number. Find out which "
    "is the customer's, then record it on the device connection's page.",
)


def _call_rows(db: Any, scope: Any, ids: Any) -> Any:
    return db.scalars(
        select(AcsCallIn).where(
            AcsCallIn.tenant_id == scope.tenant_id, AcsCallIn.id.in_(list(ids))
        )
    )


def _recorded(db: Any, tenant_id: UUID, serial: str) -> tuple[str, Any]:
    """``(words, the record)`` for the serial a device states."""
    from dotmac_network_control import call_ins

    held = call_ins.records_of(db, tenant_id, serial)
    if len(held) == 1:
        return held[0].device_ref, held[0]
    return ("Two device records" if held else "None recorded"), None


def _recorded_device(db: Any, scope: Any, ids: Any, viewer: object) -> dict[UUID, str]:
    return {
        row.id: _recorded(db, scope.tenant_id, row.serial_number)[0]
        for row in _call_rows(db, scope, ids)
    }


def _recorded_customer(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """The name only to a person who may see customers."""
    said: dict[UUID, str] = {}
    for row in _call_rows(db, scope, ids):
        access = _recorded(db, scope.tenant_id, row.serial_number)[1]
        if access is None:
            continue
        said[row.id] = acts.customer_said(
            db, scope.tenant_id, access.account_id, may=viewer.holds(acts.NAMES)
        )
    return said


def _serial_said(db: Any, scope: Any, ids: Any, viewer: object) -> dict[UUID, str]:
    from dotmac_network_control import call_ins

    return {
        row.id: "Another device says this serial number too"
        for row in _call_rows(db, scope, ids)
        if call_ins.said_twice(db, scope.tenant_id, row)
    }


def _take_in_shows(ctx: ListContext, record_id: Any) -> list[tuple[Any, str]]:
    """Whose device the question is about."""
    row = ctx.db.get(AcsCallIn, UUID(str(record_id)))
    if row is None or row.tenant_id != ctx.tenant_id:
        return []
    said, access = _recorded(ctx.db, ctx.tenant_id, row.serial_number)
    shown = [(acts.word("shown.recorded_device", "Recorded device"), said)]
    if access is not None:
        whose = acts.customer_said(
            ctx.db, ctx.tenant_id, access.account_id, may=ctx.can(acts.NAMES)
        )
        shown.append((acts.word("shown.customer", "Customer"), whose))
    return shown


def _take_in(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    # here, not at the top: call_ins imports the job module, which imports this
    from dotmac_network_control import call_ins

    row = ctx.db.get(AcsCallIn, record_id)
    if (
        row is not None
        and row.tenant_id == ctx.tenant_id
        and row.state != "taken_in"
        and call_ins.said_twice(ctx.db, ctx.tenant_id, row)
    ):
        raise ActionRefused(_SAID_TWICE)
    if not call_ins.take_in(ctx.db, ctx.tenant_id, record_id):
        raise ActionRefused(_NOT_WAITING)


CALL_IN: Final = resource(
    AcsCallIn,
    changes=False,
    computed=(
        computed("recorded_device", "Recorded device", _recorded_device),
        computed("recorded_customer", "Customer", _recorded_customer),
        computed("serial_said", "Look at", _serial_said),
    ),
    asks_rights=rights_where_installed(acts.NAMES),
    actions=(
        record_kind.action(
            "take_in",
            acts.word("action.take_in", "Take in"),
            "network_control.device_access.change",
            _take_in,
            refusals=(_NOT_WAITING, _SAID_TWICE),
            shows=_take_in_shows,
            confirm=acts.word(
                "confirm.take_in",
                "Is this the recorded device? It will be given that customer's "
                "sign-in.",
            ),
        ),
    ),
)

existing(
    DeviceCustodyEvent,
    kind(
        "custody_event",
        "Custody move",
        read="network_control.custody_event.read",
        change="network_control.custody_event.change",
        lifecycle=none("a line of history"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="device_ref",
        plural="Custody history",
        ends=kept("History of a device."),
        never_from_file="The system writes it where custody moves.",
    ),
    forms=True,
    device_ref=text("Serial or name", 120, uses=_NAMED),
    # no key: the move stays when the device's record goes
    access_id=reference(
        "Device",
        why="history: the move stays when the device's record goes",
        uses=Use.FILTER,
    ),
    at=moment("When", uses=_SHOWN | Use.SORT),
    was=choice("From", Custody, uses=_SHOWN),
    became=choice("To", Custody, uses=_SHOWN),
    # ids: the page says the person's and the customer's names instead
    by_ref=text("By", 200),
    why=text("Why", 240, uses=_SHOWN),
    whose=text("Service", 200),
)


def _custody_rows(db: Any, scope: Any, ids: Any) -> list[DeviceCustodyEvent]:
    return list(
        db.scalars(
            select(DeviceCustodyEvent).where(
                DeviceCustodyEvent.tenant_id == scope.tenant_id,
                DeviceCustodyEvent.id.in_(list(ids)),
            )
        )
    )


def _id_in(said: str | None) -> UUID | None:
    try:
        return UUID(said or "")
    except ValueError:
        return None


def _moved_by(db: Any, scope: Any, ids: Any, viewer: object) -> dict[UUID, str]:
    rows = _custody_rows(db, scope, ids)
    people = {row.id: _id_in(row.by_ref) for row in rows}
    names = dict(
        db.execute(
            select(Party.id, Party.display_name).where(
                Party.tenant_id == scope.tenant_id,
                Party.id.in_([one for one in people.values() if one]),
            )
        ).all()
    )
    return {
        key: "The system, by itself"
        if who is None
        else names.get(who) or "Somebody no longer on record"
        for key, who in people.items()
    }


def _moved_for(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """The customer of the service it was taken from or went to; the name only
    to a person who may see customers."""
    said: dict[UUID, str] = {}
    for row in _custody_rows(db, scope, ids):
        if not row.whose:
            continue
        service = _id_in(row.whose)
        account = service and desired.account_of(db, scope.tenant_id, str(service))
        said[row.id] = acts.customer_said(
            db, scope.tenant_id, account or None, may=viewer.holds(acts.NAMES)
        )
    return said


CUSTODY_EVENT: Final = resource(
    DeviceCustodyEvent,
    changes=False,
    computed=(
        computed("by_name", "By", _moved_by),
        computed("customer_name", "Customer", _moved_for),
    ),
    asks_rights=rights_where_installed(acts.NAMES),
    **_of(DeviceCustodyEvent, "access_id", "of_device", "device_access", "Device"),
)

RESOURCES: Final = (
    CUSTODY_EVENT,
    CALL_IN,
    LOGIN_MOVE,
    SENDING,
    PAGE_RULE,
    CONFIG_COPY,
    CONFIG_LINE,
    CONFIG_COMPARISON,
    CONFIG_COMPARISON_LINE,
    CONFIG_DOWNLOAD,
    DEVICE_ACCESS,
    DEVICE_SECRET,
    DEVICE_SECTION,
    DEVICE_CHANGE,
    DEVICE_ROLLOUT,
    DEVICE_RESTART,
    DEVICE_FIRMWARE,
    OLT_PROFILE,
    WIREGUARD_PEER,
    SIGN_IN_PROFILE,
    DEVICE_PRESET,
    DEVICE_PRESET_DEVICE,
)


def _approve(locked: Locked, record: Any, value: Act, now: datetime) -> Sequence[Any]:
    record.approved_by = locked.actor_id
    return ()


def _moved_by_hand(
    locked: Locked, record: Any, was: Custody, why: str, now: datetime
) -> None:
    db = object_session(record)
    assert db is not None
    custody_events.moved(
        db, record, was, Custody.CLEARING, at=now, why=why, by=str(locked.actor_id)
    )


def _received(locked: Locked, record: Any, value: Act, now: datetime) -> Sequence[Any]:
    desired.mark_received(record, now)
    _moved_by_hand(locked, record, Custody.OFF_SERVICE, "received back", now)
    return ()


def _cleared(locked: Locked, record: Any, value: Act, now: datetime) -> Sequence[Any]:
    """A person reset the device. The job still confirms nothing waits."""
    record.reset_due = False
    record.reset_ref = record.custody_because = None
    record.custody_since = now
    for change in locked.all(DeviceChange):
        desired.move_change(
            change, ChangeStatus.CANCELLED, reasons.said("device_released")
        )
    why = value.reason.strip() or "reset by hand and checked"
    _moved_by_hand(locked, record, Custody.TO_LOOK_AT, why, now)
    return ()


def _uncertain(
    db: Session, tenant_id: UUID, access_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    return {
        DeviceChange: db.scalars(
            select(DeviceChange.id).where(
                DeviceChange.tenant_id == tenant_id,
                DeviceChange.access_id == access_id,
                DeviceChange.state == ChangeStatus.UNKNOWN,
            )
        ).all()
    }


def _cancel(locked: Locked, record: Any, value: Act, now: datetime) -> Sequence[Any]:
    record.reason = value.reason.strip()[:120]
    return ()


def _unsent(
    db: Session, tenant_id: UUID, rollout_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    return {
        DeviceChange: db.scalars(
            select(DeviceChange.id).where(
                DeviceChange.tenant_id == tenant_id,
                DeviceChange.rollout_id == rollout_id,
                DeviceChange.state.in_((ChangeStatus.APPROVAL, ChangeStatus.APPROVED)),
            )
        ).all()
    }


def _sent_any(record: Any) -> bool:
    db = object_session(record)
    assert db is not None
    sent = (
        ChangeStatus.WAITING,
        ChangeStatus.DONE,
        ChangeStatus.REFUSED,
        ChangeStatus.UNKNOWN,
    )
    return (
        db.scalar(
            select(DeviceChange.id)
            .where(
                DeviceChange.tenant_id == record.tenant_id,
                DeviceChange.rollout_id == record.id,
                DeviceChange.state.in_(sent),
            )
            .limit(1)
        )
        is not None
    )


def _stop(locked: Locked, record: Any, value: Act, now: datetime) -> Sequence[Any]:
    # stopped halfway, what it repairs stays half repaired: a person's choice
    if under_a_rule() and _sent_any(record):
        raise ConflictError(
            "Some of it was already sent. A person stops it.", code="blocked"
        )
    record.stopped_because = value.reason.strip()[:120]
    for change in locked.all(DeviceChange):
        desired.move_change(
            change, ChangeStatus.CANCELLED, reasons.said("group_stopped")
        )
    return ()


#: (on whose page, which list, its filter, what is shown, the heading)
RELATIONS: Final = tuple(
    RelationSpec(
        key=key,
        label=acts.word(f"relation.{key}", said),
        of=of,
        list_code=of_resource.data.code,
        filter=by,
        columns=columns,
    )
    for key, said, of, of_resource, by, columns in (
        (
            "custody_history",
            "Custody history",
            "device_access",
            CUSTODY_EVENT,
            "of_device",
            ("at", "was", "became", "by_name", "why"),
        ),
        (
            "preset_devices",
            "Devices compared",
            "device_preset",
            DEVICE_PRESET_DEVICE,
            "of_preset",
            ("device_ref", "state"),
        ),
        (
            "configurations",
            "Kept configurations",
            "device_access",
            CONFIG_COPY,
            "of_device",
            ("taken_at", "line_count"),
        ),
        (
            "raw_downloads",
            "Raw downloads",
            "device_access",
            CONFIG_DOWNLOAD,
            "of_device",
            ("downloaded_at", "downloaded_by"),
        ),
        (
            "configuration_lines",
            "Lines",
            "config_copy",
            CONFIG_LINE,
            "of_configuration",
            ("number", "line"),
        ),
        (
            "comparisons",
            "Comparisons",
            "config_copy",
            CONFIG_COMPARISON,
            "of_configuration",
            ("made_at", "differences"),
        ),
        (
            "compared_lines",
            "Compared lines",
            "config_comparison",
            CONFIG_COMPARISON_LINE,
            "of_comparison",
            ("number", "mark", "line"),
        ),
    )
)
