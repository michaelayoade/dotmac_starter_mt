"""Settings of device changes. Every default is the careful one."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

NETWORK_DOMAIN: Final = SettingDomain("network")


def _spec(
    key: str,
    kind: str,
    default: object,
    label: str,
    said: str,
    low: int | None = None,
    high: int | None = None,
    **more: object,
) -> SettingSpec:
    return SettingSpec(
        domain=NETWORK_DOMAIN,
        key=key,
        value_type=SettingValueType(kind),
        default=default,
        label=label,
        description=said,
        min_value=low,
        max_value=high,
        **more,  # type: ignore[arg-type]
    )


NEEDS_APPROVAL = _spec(
    "change_needs_approval",
    "boolean",
    True,
    "A device change waits for approval",
    "Each planned change waits for a person before it is sent.",
)
AUTOMATIC_REPAIR = _spec(
    "automatic_repair",
    "boolean",
    False,
    "Put devices back by itself",
    "Where a device differs from what it should be, plan the change by itself.",
)
ROLLOUT_BATCH = _spec(
    "rollout_batch",
    "integer",
    5,
    "Devices at once in a group change",
    "After the first device has succeeded.",
    1,
    100,
)
LOOK_MINUTES = _spec(
    "look_valid_minutes",
    "integer",
    15,
    "A look at a device counts for (minutes)",
    "A change is planned only from a look this recent.",
    1,
    1440,
)
VLAN_PARAMETERS = _spec(
    "vlan_parameters",
    "string",
    "",
    "Customer device values that hold the service VLAN",
    "Parameter paths, separated by commas. Empty: a service with a VLAN is refused.",
)
REMOTE_ACCESS_PARAMETERS = _spec(
    "remote_access_parameters",
    "string",
    "",
    "Customer device values that open access from outside",
    'JSON: path to {"open", "closed", "type"}, or {"until": true, "type"} where '
    "the device can end access itself. Empty: no new access.",
)

KEEP_EVERY_HOURS = _spec(
    "configuration_every_hours",
    "integer",
    24,
    "Hours between checks of a router's or OLT's configuration",
    "A changed configuration is kept. 0: only when asked.",
    0,
    720,
)
KEEP_COUNT = _spec(
    "configuration_keep_count",
    "integer",
    20,
    "Configurations kept for a device",
    "The newest is always kept.",
    1,
    200,
)
KEEP_DAYS = _spec(
    "configuration_keep_days",
    "integer",
    365,
    "Days an earlier configuration is kept",
    "The newest is always kept.",
    1,
    3650,
)

RESET_ON_RELEASE = _spec(
    "reset_on_release",
    "boolean",
    True,
    "Reset a device when it is received back",
    "By the ACS where it can be; off, or where it can't, a person resets it. "
    "Either way it goes to nobody else until the reset is confirmed.",
)
RESET_PROBE = _spec(
    "reset_probe_parameter",
    "string",
    "",
    "Customer device value read before a reset",
    "A parameter path the devices answer. Empty: reset by hand.",
)
WIFI_NAME_PARAMETERS = _spec(
    "wifi_name_parameters",
    "string",
    "",
    "Customer device values that hold the Wi-Fi name",
    "Parameter paths, separated by commas. Empty: not changed by customers.",
)
WIFI_KEY_PARAMETERS = _spec(
    "wifi_key_parameters",
    "string",
    "",
    "Customer device values that hold the Wi-Fi key",
    "Parameter paths, separated by commas. Empty: not changed by customers.",
)
LAN_ADDRESS_PARAMETERS = _spec(
    "lan_address_parameters",
    "string",
    "",
    "Customer device values that hold the home network address",
    "Parameter paths, separated by commas. Empty: not changed here.",
)
LAN_MASK_PARAMETERS = _spec(
    "lan_mask_parameters",
    "string",
    "",
    "Customer device values that hold the home network mask",
    "Parameter paths, separated by commas. Empty: not changed here.",
)
LAN_POOL_START_PARAMETERS = _spec(
    "lan_pool_start_parameters",
    "string",
    "",
    "Customer device values that hold the first address given out at home",
    "Parameter paths, separated by commas. Empty: not changed here.",
)
LAN_POOL_END_PARAMETERS = _spec(
    "lan_pool_end_parameters",
    "string",
    "",
    "Customer device values that hold the last address given out at home",
    "Parameter paths, separated by commas. Empty: not changed here.",
)
LAN_DNS_PARAMETERS = _spec(
    "lan_dns_parameters",
    "string",
    "",
    "Customer device values that hold the name servers given out at home",
    "Parameter paths, separated by commas. Empty: not changed here.",
)
CUSTOMER_WIFI = _spec(
    "customer_wifi_change",
    "boolean",
    False,
    "Customers change their own Wi-Fi",
    "In their portal, for the home devices recorded as theirs; at a company, "
    "the contacts who may see services. Only while it can be sent to the "
    "device at once.",
)
CUSTOMER_LAN_CHANGE = _spec(
    "customer_lan_change",
    "boolean",
    False,
    "Customers change their home network",
    "Address, mask, addresses given out and name servers. A wrong value cuts "
    "their home off.",
)
OWN_CHANGES_A_DAY = _spec(
    "customer_changes_a_day",
    "integer",
    3,
    "Changes a customer may make to one device in a day",
    "Wi-Fi and home network together.",
    1,
    50,
)
LOGIN_CONNECTION = _spec(
    "login_connection",
    "string",
    "",
    "Connection to the sign-in server",
    "The connection that holds router logins.",
    # chosen on a row of "what may be sent", never typed
    owned_by="network_control.sending.login_server",
    change_in="Sending to equipment",
)
LOGIN_END_SESSION_KINDS = _spec(
    "login_end_session_kinds",
    "string",
    "login, automatic, fixed, hotspot",
    "Kinds of login where a stop ends the running session",
    "Every reason of a stop ends it: non-payment, suspension, the end of the "
    "service. Separated by commas; other kinds are only refused at the next "
    "sign-in.",
)
LOGIN_RESTART_SESSION_KINDS = _spec(
    "login_restart_session_kinds",
    "string",
    "",
    "Kinds of login where another speed or address restarts the session",
    "Separated by commas. Other kinds get it at their next sign-in.",
)
LOGIN_MOVES_ON = _spec(
    "login_moves_on",
    "boolean",
    False,
    "Logins may be moved to another sign-in server",
    "Offers the move on sending to equipment.",
)

RETRY_FIRST_MINUTES = _spec(
    "retry_first_minutes",
    "integer",
    5,
    "Minutes before a change is tried again",
    "Doubled after each further try.",
    1,
    1440,
)
RETRY_LONGEST_MINUTES = _spec(
    "retry_longest_minutes",
    "integer",
    360,
    "Longest wait before a change is tried again, in minutes",
    "A change is tried again at least this often.",
    1,
    10080,
)

NONPAYMENT_FORM = _spec(
    "nonpayment_form",
    "string",
    "refuse",
    "A switch-off for non-payment",
    "refuse, message_page or remove.",
    # changed by its own action, which says how many it moves
    owned_by="network_control.sending.nonpayment",
    change_in="Sending to equipment",
)
MESSAGE_PAGE_LIST = _spec(
    "message_page_list",
    "string",
    "suspended",
    "Blocked list the routers send to the message page",
    "The address list your routers' rules name.",
)
MESSAGE_PAGE_SPEED = _spec(
    "message_page_speed",
    "string",
    "512k/512k",
    "Speed of a customer on the message page",
    "Up/down. It holds even where a router fails to block.",
)
MESSAGE_PAGE_SEEN_DAYS = _spec(
    "message_page_seen_days",
    "integer",
    30,
    "Days a sign-in address counts",
    "A server with a session this lately must be a marked, ready router.",
)
MESSAGE_PAGE_READY_HOURS = _spec(
    "message_page_ready_hours",
    "integer",
    24,
    "Hours a router's reading stays good for the message page",
    "Older: the customer is refused instead.",
    1,
    720,
)
HARM_NUMBER = _spec(
    "login_harm_limit_number",
    "integer",
    10,
    "Logins that may lose something in 24 hours",
    "Switched off, renamed, slowed, given a new password or ended.",
    1,
    100000,
)
HARM_PERCENT = _spec(
    "login_harm_limit_percent",
    "integer",
    5,
    "The same as a share of all logins, in percent",
    "Whichever of the two is reached first.",
    1,
    100,
)
CHANGES_PER_RUN = _spec(
    "login_changes_per_run",
    "integer",
    20,
    "Sign-in changes sent in one run",
    "Putting a login back on is not counted.",
    1,
    1000,
)
OLT_ADDITIONS_PER_HOUR = _spec(
    "olt_additions_per_hour",
    "integer",
    10,
    "Customer devices registered on one OLT in an hour",
    "",
    1,
    100,
)
OLT_SAVE_WAIT_MINUTES = _spec(
    "olt_save_wait_minutes",
    "integer",
    5,
    "Minutes after a write that an OLT is saved although more is queued",
    "",
    1,
    60,
)
OLT_UNSAVED_MINUTES = _spec(
    "olt_unsaved_warning_minutes",
    "integer",
    60,
    "Minutes an OLT may hold unsaved changes before it is shown as trouble",
    "",
    1,
    10080,
)
FAILURES_TOLD_MINUTES = _spec(
    "change_failures_told_after_minutes",
    "integer",
    30,
    "Minutes a failed change stands before it is an alarm",
    "0: never. Who is told is set on monitoring. A service that should be on "
    "and is not is still listed among the alarms, without a message.",
    0,
    10080,
)
STOP_AFTER_FAILURES = _spec(
    "login_stop_after_failures",
    "integer",
    3,
    "Failures in a row that stop sending to a server",
    "A person starts it again.",
    1,
    100,
)
CLOCK_SKEW_MINUTES = _spec(
    "clock_skew_minutes",
    "integer",
    5,
    "Minutes the clock may differ from the database's",
    "Beyond this nothing is sent to a sign-in server.",
    1,
    60,
)

FORMER_REPORT_MINUTES = _spec(
    "former_report_minutes",
    "integer",
    30,
    "Minutes a sign-in may take to be reported",
    "After a login changed hands, the sessions are asked once more this much"
    " later, and the former holder's late ones ended.",
    1,
    1440,
)

SIGNAL_MINUTES = _spec(
    "signal_read_minutes",
    "integer",
    0,
    "Minutes between readings of customer signal on each OLT",
    "Reads only. 0: not read.",
    0,
    1440,
)
SIGNAL_LEVELS_PER_RUN = _spec(
    "signal_levels_per_run",
    "integer",
    20,
    "Devices asked for their signal level in one reading of an OLT",
    "Those longest not asked go first.",
    0,
    200,
)
ACS_SILENT_MINUTES = _spec(
    "acs_silent_minutes",
    "integer",
    1500,
    "Minutes without a report before a customer router counts as down",
    "For watched routers behind an ACS. Longer than their report interval.",
    10,
    10080,
)
WEAK_SIGNAL_DBM = _spec(
    "weak_signal_dbm",
    "integer",
    -27,
    "Signal below this is weak (dBm)",
    "",
    -40,
    0,
)
DARK_PERCENT = _spec(
    "dark_port_percent",
    "integer",
    50,
    "Share of a port's devices without light that is an outage (percent)",
    "",
    1,
    100,
)
DARK_LEAST = _spec(
    "dark_port_least",
    "integer",
    3,
    "Fewest devices without light that is an outage",
    "",
    1,
    1000,
)
SIGNAL_SPECS: Final = (
    SIGNAL_MINUTES,
    SIGNAL_LEVELS_PER_RUN,
    WEAK_SIGNAL_DBM,
    DARK_PERCENT,
    DARK_LEAST,
    ACS_SILENT_MINUTES,
)
DEVICE_CHECKS = _spec(
    "device_checks",
    "boolean",
    False,
    "Ask a customer device for its connected devices, ping and traceroute",
    "A button on the device. Off: not offered.",
)
READ_NEIGHBOURS = _spec(
    "read_neighbour_links",
    "boolean",
    False,
    "Read from routers which devices they see next to them",
    "Once a day, listed beside the recorded links. Off: nothing is read.",
)


def _management_servers(db: Any, tenant_id: UUID | None) -> tuple[tuple[str, str], ...]:
    """The connections that can tell of devices which called in."""
    # here: the reading job imports this module
    from dotmac_network_control import connections

    if tenant_id is None:
        return ()
    return connections.offered(db, tenant_id, ("acs.device.registered.v1",))


def _a_server_set_up(db: Any, tenant_id: UUID | None, value: object) -> None:
    if value and value not in dict(_management_servers(db, tenant_id)):
        raise ValueError("choose a connection that is set up")


CALL_IN_CONNECTION = _spec(
    "call_in_connection",
    "string",
    "",
    "Management server whose new devices are listed",
    "A connection that is set up. A device of a recorded serial is taken in; "
    "nothing is sent. Not chosen: not read.",
    choices=_management_servers,
    write_check=_a_server_set_up,
)
CALL_IN_SERVER_CLOSED = _spec(
    "call_in_server_admits_only_ours",
    "boolean",
    False,
    "The management server lets in only our own devices",
    "Yes only where a device must sign in or come over the closed management "
    "network: a recorded serial is then taken in by itself. No: a person does.",
)
DEVICE_CHECKS_HOURLY = _spec(
    "device_checks_per_hour",
    "integer",
    4,
    "Checks of one customer device in an hour",
    "",
    1,
    60,
)
DEVICE_CHECK_TARGETS = _spec(
    "device_check_targets",
    "string",
    "",
    "Names and own addresses a customer device may ping or trace",
    "Separated by commas. Any other target is a public address.",
)
DEVICE_CHECK_OWN = _spec(
    "device_check_own_ranges",
    "string",
    "",
    "Your own address ranges, never pinged or traced unless listed above",
    "Ranges like 192.0.2.0/24, separated by commas. While empty, only the "
    "names and addresses listed above are taken.",
)
DEVICE_HOME_DAYS = _spec(
    "device_home_list_days",
    "integer",
    7,
    "Days a list of a customer's connected devices is kept",
    "",
    1,
    30,
)
DEVICE_FIRMWARE = _spec(
    "device_firmware",
    "boolean",
    False,
    "Load firmware onto customer devices",
    "One device first, then a few at a time. Off: nothing is sent.",
)
FIRMWARE_PER_RUN = _spec(
    "firmware_devices_at_once",
    "integer",
    5,
    "Customer devices loading firmware at once",
    "",
    1,
    100,
)
FIRMWARE_FROM_HOUR = _spec(
    "firmware_from_hour",
    "integer",
    1,
    "Firmware loads from this hour",
    "In the company's time. The same as the last hour: all day.",
    0,
    23,
)
FIRMWARE_UNTIL_HOUR = _spec(
    "firmware_until_hour",
    "integer",
    5,
    "Firmware loads until this hour",
    "",
    0,
    23,
)
FIRMWARE_SPECS: Final = (
    DEVICE_FIRMWARE,
    FIRMWARE_PER_RUN,
    FIRMWARE_FROM_HOUR,
    FIRMWARE_UNTIL_HOUR,
)
DEVICE_PRESETS = _spec(
    "device_presets",
    "boolean",
    False,
    "Give preset values to many customer devices",
    "One device first, then a few at a time. Off: nothing is sent.",
)
PRESET_DEVICES_AT_MOST = _spec(
    "preset_devices_at_most",
    "integer",
    10,
    "Devices one preset may change at once",
    "",
    1,
    1000,
)
PRESET_SPECS: Final = (DEVICE_PRESETS, PRESET_DEVICES_AT_MOST)
CHECK_SPECS: Final = (
    READ_NEIGHBOURS,
    CALL_IN_CONNECTION,
    CALL_IN_SERVER_CLOSED,
    DEVICE_CHECKS,
    DEVICE_CHECKS_HOURLY,
    DEVICE_CHECK_TARGETS,
    DEVICE_CHECK_OWN,
    DEVICE_HOME_DAYS,
)

#: What is done to a customer's own device, shown apart.
HOME_SPECS: Final = (
    CUSTOMER_WIFI,
    CUSTOMER_LAN_CHANGE,
    OWN_CHANGES_A_DAY,
    RESET_ON_RELEASE,
    RESET_PROBE,
    WIFI_NAME_PARAMETERS,
    WIFI_KEY_PARAMETERS,
    LAN_ADDRESS_PARAMETERS,
    LAN_MASK_PARAMETERS,
    LAN_POOL_START_PARAMETERS,
    LAN_POOL_END_PARAMETERS,
    LAN_DNS_PARAMETERS,
)
SPECS: Final = (
    *SIGNAL_SPECS,
    *CHECK_SPECS,
    *FIRMWARE_SPECS,
    *PRESET_SPECS,
    *HOME_SPECS,
    NONPAYMENT_FORM,
    MESSAGE_PAGE_LIST,
    MESSAGE_PAGE_SPEED,
    MESSAGE_PAGE_SEEN_DAYS,
    MESSAGE_PAGE_READY_HOURS,
    HARM_NUMBER,
    HARM_PERCENT,
    CHANGES_PER_RUN,
    OLT_ADDITIONS_PER_HOUR,
    OLT_SAVE_WAIT_MINUTES,
    OLT_UNSAVED_MINUTES,
    FAILURES_TOLD_MINUTES,
    STOP_AFTER_FAILURES,
    CLOCK_SKEW_MINUTES,
    FORMER_REPORT_MINUTES,
    RETRY_FIRST_MINUTES,
    RETRY_LONGEST_MINUTES,
    LOGIN_CONNECTION,
    LOGIN_END_SESSION_KINDS,
    LOGIN_RESTART_SESSION_KINDS,
    LOGIN_MOVES_ON,
    NEEDS_APPROVAL,
    AUTOMATIC_REPAIR,
    ROLLOUT_BATCH,
    LOOK_MINUTES,
    VLAN_PARAMETERS,
    REMOTE_ACCESS_PARAMETERS,
    KEEP_EVERY_HOURS,
    KEEP_COUNT,
    KEEP_DAYS,
)
#: Those of sending to a sign-in server, shown apart.
SENDING_SPECS: Final = (
    NONPAYMENT_FORM,
    MESSAGE_PAGE_LIST,
    MESSAGE_PAGE_SPEED,
    MESSAGE_PAGE_SEEN_DAYS,
    MESSAGE_PAGE_READY_HOURS,
    HARM_NUMBER,
    HARM_PERCENT,
    CHANGES_PER_RUN,
    STOP_AFTER_FAILURES,
    CLOCK_SKEW_MINUTES,
    FORMER_REPORT_MINUTES,
    LOGIN_CONNECTION,
    LOGIN_END_SESSION_KINDS,
    LOGIN_RESTART_SESSION_KINDS,
    LOGIN_MOVES_ON,
    RETRY_FIRST_MINUTES,
    RETRY_LONGEST_MINUTES,
)
register_specs(list(SPECS))
