"""Capability configuration: one FreeRADIUS SQL target per installation.

The DSN is credential material and therefore a secret binding, never config.
Everything here is safe to persist in a configuration revision: table names,
render constants and poll bounds. `target_ref` is the opaque name results
carry back so a multi-target fleet can tell its evidence apart.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from dotmac_connector_freeradius.render import RenderConfig

CONFIG_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "target_ref": {"type": "string", "minLength": 1, "maxLength": 120},
        "radcheck_table": {"type": "string", "maxLength": 64},
        "radreply_table": {"type": "string", "maxLength": 64},
        "radusergroup_table": {"type": "string", "maxLength": 64},
        "radacct_table": {"type": "string", "maxLength": 64},
        "radpostauth_table": {"type": "string", "maxLength": 64},
        "nas_table": {"type": "string", "maxLength": 64},
        "owner_table": {"type": "string", "maxLength": 64},
        "unmarked_logins": {"type": "string", "enum": ["others", "free"]},
        "only_server": {"type": "boolean"},
        # Names of the attribute and operator a login's line is written
        # with; not called "password": settings named so are refused.
        "login_attribute": {"type": "string", "maxLength": 64},
        "login_op": {"type": "string", "maxLength": 4},
        "default_reply_op": {"type": "string", "maxLength": 4},
        "interim_interval_seconds": {
            "type": "integer",
            "minimum": 60,
            "maximum": 3600,
        },
        "use_group": {"type": "boolean"},
        "group_priority": {"type": "integer", "minimum": 0, "maximum": 100},
        "simultaneous_use_in_check": {"type": "boolean"},
        "active_group": {"type": ["string", "null"], "maxLength": 64},
        "captive_group": {"type": ["string", "null"], "maxLength": 64},
        "suspended_group": {"type": ["string", "null"], "maxLength": 64},
        "access_group_priority": {"type": "integer", "minimum": 0, "maximum": 100},
        "poll_limit": {"type": "integer", "minimum": 1, "maximum": 1000},
        "reread_window_seconds": {"type": "integer", "minimum": 0, "maximum": 604800},
        "clock_off_seconds": {"type": "integer", "minimum": 30, "maximum": 86400},
        "coa_timeout_seconds": {"type": "number", "minimum": 0.5, "maximum": 30},
        "lock_key_prefix": {"type": "string", "maxLength": 64},
    },
}


@dataclass(frozen=True, slots=True)
class TargetConfig:
    target_ref: str = "primary"
    radcheck_table: str = "radcheck"
    radreply_table: str = "radreply"
    radusergroup_table: str = "radusergroup"
    radacct_table: str = "radacct"
    radpostauth_table: str = "radpostauth"
    nas_table: str = "nas"
    owner_table: str = "dotmac_login_owner"
    #: "free" only where no other program writes the server.
    unmarked_logins: str = "others"
    #: Its logins stand on no other sign-in server.
    only_server: bool = False
    poll_limit: int = 200
    #: How far back accounting is read again.
    reread_window_seconds: int = 86400
    #: A server's clock off by more is named on the connection, and nothing it
    #: says then is counted. Not more than the seconds a session's start may move.
    clock_off_seconds: int = 120
    coa_timeout_seconds: float = 5.0
    lock_key_prefix: str = "freeradius-projection"
    render: RenderConfig = field(default_factory=RenderConfig)


def target_config(config: Mapping[str, object]) -> TargetConfig:
    def text(name: str, default: str) -> str:
        value = config.get(name)
        return value if isinstance(value, str) and value else default

    def optional_text(name: str) -> str | None:
        value = config.get(name)
        return value if isinstance(value, str) and value else None

    def integer(name: str, default: int) -> int:
        value = config.get(name)
        return (
            value if isinstance(value, int) and not isinstance(value, bool) else default
        )

    def boolean(name: str, default: bool) -> bool:
        value = config.get(name)
        return value if isinstance(value, bool) else default

    timeout = config.get("coa_timeout_seconds")
    return TargetConfig(
        target_ref=text("target_ref", "primary"),
        radcheck_table=text("radcheck_table", "radcheck"),
        radreply_table=text("radreply_table", "radreply"),
        radusergroup_table=text("radusergroup_table", "radusergroup"),
        radacct_table=text("radacct_table", "radacct"),
        radpostauth_table=text("radpostauth_table", "radpostauth"),
        nas_table=text("nas_table", "nas"),
        owner_table=text("owner_table", "dotmac_login_owner"),
        unmarked_logins=text("unmarked_logins", "others"),
        only_server=boolean("only_server", False),
        poll_limit=integer("poll_limit", 200),
        reread_window_seconds=integer("reread_window_seconds", 86400),
        clock_off_seconds=integer("clock_off_seconds", 120),
        coa_timeout_seconds=(
            float(timeout) if isinstance(timeout, int | float) else 5.0
        ),
        lock_key_prefix=text("lock_key_prefix", "freeradius-projection"),
        render=RenderConfig(
            password_attribute=text("login_attribute", "Cleartext-Password"),
            password_op=text("login_op", ":="),
            default_reply_op=text("default_reply_op", ":="),
            interim_interval_seconds=integer("interim_interval_seconds", 300),
            use_group=boolean("use_group", True),
            group_priority=integer("group_priority", 1),
            simultaneous_use_in_check=boolean("simultaneous_use_in_check", True),
            active_group=optional_text("active_group"),
            captive_group=optional_text("captive_group"),
            suspended_group=optional_text("suspended_group"),
            access_group_priority=integer("access_group_priority", 10),
        ),
    )


__all__ = ["CONFIG_SCHEMA", "TargetConfig", "target_config"]
