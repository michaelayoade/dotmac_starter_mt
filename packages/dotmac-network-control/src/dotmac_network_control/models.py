"""Provider-neutral command lifecycle persistence in ``mod_netctrl``."""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime

from dotmac_kernel import table_words
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.namespaces import module_schema
from dotmac_kernel.record_secrets import Secret, SecretValue
from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

SCHEMA = module_schema("netctrl")


class Command(Base):
    __tablename__ = "commands"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_commands_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "correlation_ref", name="uq_netctrl_command_correlation"
        ),
        Index("ix_netctrl_commands_state", "tenant_id", "state", "requested_at"),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    operation_code: Mapped[str] = mapped_column(String(120), nullable=False)
    target_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    capability_code: Mapped[str] = mapped_column(String(160), nullable=False)
    parameters: Mapped[list[list[str]]] = mapped_column(JSON, nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    correlation_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    requested_by_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    terminal_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CommandEvent(Base):
    __tablename__ = "command_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_events_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "command_id"],
            [f"{SCHEMA}.commands.tenant_id", f"{SCHEMA}.commands.id"],
            name="fk_netctrl_events_command",
            ondelete="CASCADE",
        ),
        Index("ix_netctrl_events_command", "tenant_id", "command_id", "occurred_at"),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    command_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    event_type: Mapped[str] = mapped_column(String(80), nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    payload: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class Dispatch(Base):
    __tablename__ = "dispatches"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_dispatches_tenant_id_id"),
        UniqueConstraint("tenant_id", "dispatch_ref", name="uq_netctrl_dispatch_ref"),
        ForeignKeyConstraint(
            ["tenant_id", "command_id"],
            [f"{SCHEMA}.commands.tenant_id", f"{SCHEMA}.commands.id"],
            name="fk_netctrl_dispatches_command",
            ondelete="CASCADE",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    command_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    dispatch_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    plugin_capability: Mapped[str] = mapped_column(String(160), nullable=False)
    dispatched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class ExecutionEvidenceRow(Base):
    __tablename__ = "execution_evidence"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_execution_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "dispatch_ref",
            "result_fingerprint",
            name="uq_netctrl_execution_result",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "command_id"],
            [f"{SCHEMA}.commands.tenant_id", f"{SCHEMA}.commands.id"],
            name="fk_netctrl_execution_command",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "dispatch_ref"],
            [f"{SCHEMA}.dispatches.tenant_id", f"{SCHEMA}.dispatches.dispatch_ref"],
            name="fk_netctrl_execution_dispatch",
            ondelete="RESTRICT",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    command_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    dispatch_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    outcome: Mapped[str] = mapped_column(String(24), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    result_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(120))


class ReconciliationRun(Base):
    __tablename__ = "reconciliation_runs"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_netctrl_reconciliation_tenant_id_id"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "command_id"],
            [f"{SCHEMA}.commands.tenant_id", f"{SCHEMA}.commands.id"],
            name="fk_netctrl_reconciliation_command",
            ondelete="CASCADE",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    command_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    missing_dispatch_refs: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    unexpected_dispatch_refs: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    changed: Mapped[bool] = mapped_column(nullable=False)
    reconciled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


# ── what a device should look like ──────────────────────────────────────────


class ChangeStatus(enum.StrEnum):
    APPROVAL = "approval"  # planned, waiting for a person
    APPROVED = "approved"
    WAITING = "waiting"  # handed over; the device has not answered
    DONE = "done"  # carried out and read back
    REFUSED = "refused"
    NOT_SENT = "not_sent"
    UNKNOWN = "unknown"  # sent, answer lost: looked at, never sent again
    CANCELLED = "cancelled"


#: While a change is in one of these, its device takes no other.
OPEN_STATES: tuple[ChangeStatus, ...] = (
    ChangeStatus.APPROVAL,
    ChangeStatus.APPROVED,
    ChangeStatus.WAITING,
    ChangeStatus.UNKNOWN,
)


class LoginMoveState(enum.StrEnum):
    MOVING = "moving"
    STOPPED = "stopped"
    DONE = "done"
    TURNING_BACK = "turning_back"
    #: Stopped while turning back: going on turns back again.
    RETURN_STOPPED = "return_stopped"
    TURNED_BACK = "turned_back"


class CallInState(enum.StrEnum):
    UNKNOWN = "unknown"
    #: Its serial is a recorded device's: a person takes it in.
    WAITING = "waiting"
    TAKEN_IN = "taken_in"
    #: The record of its serial says something else: a person looks.
    SORT_OUT = "sort_out"


class RolloutStatus(enum.StrEnum):
    RUNNING = "running"
    STOPPED = "stopped"


def _words(values: type[enum.StrEnum]) -> Enum:
    return Enum(
        values,
        native_enum=False,
        values_callable=lambda cls: [item.value for item in cls],
        length=16,
    )


def _tenant() -> Mapped[uuid.UUID]:
    return mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class MessagePageRule(Base):
    """Whether non-payment shows a message page instead of refusing, for a plan,
    group, place or service."""

    __tablename__ = "message_page_rules"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_pagerule_id"),
        UniqueConstraint(
            "tenant_id", "scope", "target_ref", name="uq_netctrl_pagerule_target"
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant()
    scope: Mapped[str] = mapped_column(String(8), nullable=False)
    target_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    allow: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    grounds: Mapped[str] = mapped_column(String(120), nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )


class SignIns(enum.StrEnum):
    YES = "yes"
    NO = "no"


class Custody(enum.StrEnum):
    """Whether a device may be handed to a customer."""

    OK = "ok"
    OFF_SERVICE = "off_service"
    CLEARING = "clearing"
    TO_LOOK_AT = "to_look_at"


class DeviceAccess(Base):
    """One device the network records, and the connection that reaches it. A
    device with a login of its own has a connection of its own: passwords stay
    on the connections page."""

    __tablename__ = "device_access"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_access_id"),
        UniqueConstraint("tenant_id", "device_ref", name="uq_netctrl_access_device"),
        UniqueConstraint(
            "tenant_id",
            "connection",
            "address",
            name="uq_netctrl_access_address",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant()
    device_ref: Mapped[str] = mapped_column(String(120), nullable=False)
    device_type: Mapped[str] = mapped_column(String(16), nullable=False)
    #: The connection's name on the connections page.
    connection: Mapped[str] = mapped_column(String(160), nullable=False)
    #: For a connection shared by a group: where this device is.
    address: Mapped[str | None] = mapped_column(String(64))
    #: For the ACS: the device's own id there.
    remote_ref: Mapped[str | None] = mapped_column(String(200))
    custody: Mapped[Custody] = mapped_column(
        _words(Custody), nullable=False, default=Custody.OK, server_default="ok"
    )
    custody_because: Mapped[str | None] = mapped_column(String(120))
    custody_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Somebody asked for its configuration to be kept now.
    config_asked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    config_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    config_failed: Mapped[str | None] = mapped_column(String(120))
    #: The customer account it is with, when whoever gave it out says one: that
    #: customer sees it and changes its Wi-Fi. Empty: no customer does.
    account_id: Mapped[uuid.UUID | None] = mapped_column()
    #: Whose it was, from taken off service until their settings are cleared.
    held_for: Mapped[str | None] = mapped_column(String(240))
    #: The device still holds the last holder's settings.
    reset_due: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    reset_ref: Mapped[str | None] = mapped_column(String(80))
    #: Whether customers sign in through this router: said by a person. Empty:
    #: nobody has said, which counts as yes.
    takes_sign_ins: Mapped[SignIns | None] = mapped_column(_words(SignIns))
    #: Its address as the login server sees it, where that is another one.
    sign_in_address: Mapped[str | None] = mapped_column(String(64))
    #: When sessions were last seen from it: the hint that it should be marked.
    sign_ins_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: A router: when its rules were last read for the message page, and what
    #: they lack. A login: why it gets the page or is refused.
    message_page_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    message_page_tried_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    message_page_missing: Mapped[str | None] = mapped_column(String(200))
    #: The list name the rules were judged for; another name is not read.
    message_page_list: Mapped[str | None] = mapped_column(String(120))
    #: A person says it hands out no IPv6 of its own; only IPv4 is checked.
    gives_no_ipv6: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    message_page_said: Mapped[str | None] = mapped_column(String(200))
    #: A sign-in chosen for sending while its server sends only to chosen ones.
    send_chosen: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    #: When the server first held it as Starter's: taken over, or first sent.
    adopted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: For an OLT: why nothing is written, or why what was written isn't saved.
    writing: Mapped[str | None] = mapped_column(String(120))
    #: For an OLT: since when it holds changes it has not saved.
    unsaved_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The run that took this login to another server, and where it was then.
    move_id: Mapped[uuid.UUID | None] = mapped_column()
    moved_home: Mapped[str | None] = mapped_column(String(160))
    #: A login being moved: the sign-in server that has not refused it yet.
    moved_from: Mapped[str | None] = mapped_column(String(160))
    #: How many changes the customer made on ``own_day``.
    own_day: Mapped[date | None] = mapped_column(Date)
    own_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )


class DeviceSecret(Base):
    """A value of one device that is never shown: a Wi-Fi name and key, a
    login. Kept sealed; ``sent`` marks which sealed value the device took."""

    __tablename__ = "device_secrets"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_secret_id"),
        UniqueConstraint(
            "tenant_id", "access_id", "path", name="uq_netctrl_secret_place"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "access_id"],
            [f"{SCHEMA}.device_access.tenant_id", f"{SCHEMA}.device_access.id"],
            name="fk_netctrl_secret_access",
            ondelete="RESTRICT",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant()
    access_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    path: Mapped[str] = mapped_column(String(300), nullable=False)
    value_secret_sealed: Mapped[SecretValue | None] = mapped_column(Secret())
    changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent: Mapped[str | None] = mapped_column(String(64))
    #: Set when the customer chose this value themselves.
    customer_mark: Mapped[str | None] = mapped_column(String(64))
    #: Why it is not sent by itself; empty: it is wanted.
    held_why: Mapped[str | None] = mapped_column(String(16))
    #: The account the device was with when its customer gave the value.
    given_account: Mapped[uuid.UUID | None] = mapped_column()
    taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DeviceSection(Base):
    """One part of one device: what it should be, what was last seen and the
    difference. ``writer`` is the only owner that may set what it should be."""

    __tablename__ = "device_sections"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_section_id"),
        UniqueConstraint(
            "tenant_id", "access_id", "section", name="uq_netctrl_section_place"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "access_id"],
            [f"{SCHEMA}.device_access.tenant_id", f"{SCHEMA}.device_access.id"],
            name="fk_netctrl_section_access",
            ondelete="RESTRICT",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant()
    access_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    section: Mapped[str] = mapped_column(String(160), nullable=False)
    writer: Mapped[str] = mapped_column(String(60), nullable=False)
    wanted: Mapped[str] = mapped_column(Text, nullable=False)
    wanted_by: Mapped[str] = mapped_column(String(200), nullable=False)
    wanted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    seen: Mapped[str | None] = mapped_column(Text)
    seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    difference: Mapped[str | None] = mapped_column(Text)
    #: What the device accepted and can't be read back, as JSON.
    applied: Mapped[str | None] = mapped_column(Text)
    #: A switch-off for non-payment wished while it was not allowed: never sent.
    held_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: A look was asked for and not yet made.
    look_asked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    look_failed: Mapped[str | None] = mapped_column(String(120))
    #: What shuts it again, kept from the moment access from outside was
    #: opened: closing never depends on the setting still being there.
    shut: Mapped[str | None] = mapped_column(Text)


class DeviceRollout(Base):
    __tablename__ = "device_rollouts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_rollout_id"),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant()
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    #: Which part of each device is changed.
    section: Mapped[str] = mapped_column(String(160), nullable=False)
    state: Mapped[RolloutStatus] = mapped_column(_words(RolloutStatus), nullable=False)
    stopped_because: Mapped[str | None] = mapped_column(String(120))
    created_by: Mapped[str] = mapped_column(String(200), nullable=False)


class DeviceChange(Base):
    __tablename__ = "device_changes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_change_id"),
        ForeignKeyConstraint(
            ["tenant_id", "access_id"],
            [f"{SCHEMA}.device_access.tenant_id", f"{SCHEMA}.device_access.id"],
            name="fk_netctrl_change_access",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "section_id"],
            [f"{SCHEMA}.device_sections.tenant_id", f"{SCHEMA}.device_sections.id"],
            name="fk_netctrl_change_section",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "after_change_id"],
            [f"{SCHEMA}.device_changes.tenant_id", f"{SCHEMA}.device_changes.id"],
            name="fk_netctrl_change_after",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "rollout_id"],
            [f"{SCHEMA}.device_rollouts.tenant_id", f"{SCHEMA}.device_rollouts.id"],
            name="fk_netctrl_change_rollout",
            ondelete="RESTRICT",
        ),
        # one ordinary change at a time for a device, and one closing beside it
        Index(
            "uq_netctrl_one_open_change",
            "tenant_id",
            "access_id",
            "closes",
            unique=True,
            postgresql_where=text(
                "state IN ('approval', 'approved', 'waiting', 'unknown')"
                " AND after_change_id IS NULL"
            ),
            sqlite_where=text(
                "state IN ('approval', 'approved', 'waiting', 'unknown')"
                " AND after_change_id IS NULL"
            ),
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant()
    access_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    section_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    state: Mapped[ChangeStatus] = mapped_column(_words(ChangeStatus), nullable=False)
    #: What will be sent, as JSON: capability and input.
    steps: Mapped[str] = mapped_column(Text, nullable=False)
    #: What the device held before, sealed.
    before_secret_sealed: Mapped[SecretValue | None] = mapped_column(Secret())
    before_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    operation_ref: Mapped[str | None] = mapped_column(String(80))
    reason: Mapped[str | None] = mapped_column(String(120))
    requested_by: Mapped[str] = mapped_column(String(200), nullable=False)
    approved_by: Mapped[str | None] = mapped_column(String(200))
    rollout_id: Mapped[uuid.UUID | None] = mapped_column()
    #: Place in its rollout: 0 goes alone, first.
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: What a sign-in change takes from a customer; "" for none.
    harm: Mapped[str] = mapped_column(
        String(16), nullable=False, default="", server_default=""
    )
    #: It only shuts or shortens access from outside: it goes past the
    #: ordinary change and touches nothing of it.
    closes: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    #: By the database's clock.
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Sent only once that change is done: the second half of a pair.
    after_change_id: Mapped[uuid.UUID | None] = mapped_column()


#: The tables of wished state, parents first.
class DeviceRestart(Base):
    """A person asked a device to restart or be reset: who, why and how it
    ended."""

    __tablename__ = "device_restarts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_restarts_id"),
        ForeignKeyConstraint(
            ["tenant_id", "access_id"],
            [f"{SCHEMA}.device_access.tenant_id", f"{SCHEMA}.device_access.id"],
            name="fk_netctrl_restarts_access",
            ondelete="RESTRICT",
        ),
        Index(
            "uq_netctrl_one_open_restart",
            "tenant_id",
            "access_id",
            unique=True,
            postgresql_where=text("state IN ('asked', 'waiting')"),
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant()
    access_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    #: ``reboot`` or ``factory_reset``.
    what: Mapped[str] = mapped_column(String(16), nullable=False)
    why: Mapped[str] = mapped_column(String(240), nullable=False)
    asked_by: Mapped[str] = mapped_column(String(200), nullable=False)
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: ``asked``, ``waiting``, ``done``, ``refused``, ``not_sent`` or ``unknown``.
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    because: Mapped[str | None] = mapped_column(String(120))
    operation_ref: Mapped[str | None] = mapped_column(String(80))
    #: What a ping or traceroute is aimed at.
    target: Mapped[str | None] = mapped_column(String(253))
    #: What a check found, as lines.
    answer: Mapped[str | None] = mapped_column(String(4000))
    #: The devices found in a customer's home. Not one of the record's fields:
    #: taken only with its own right, and emptied after a while.
    homes: Mapped[str | None] = mapped_column(String(4000))


class DeviceFirmware(Base):
    """A firmware image the device server holds, and the version it brings."""

    __tablename__ = "device_firmware"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_firmware_id"),
        UniqueConstraint("tenant_id", "name", name="uq_netctrl_firmware_name"),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant()
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    file_name: Mapped[str] = mapped_column(String(160), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[str] = mapped_column(String(80), nullable=False)
    #: The device value that says which version it has.
    version_path: Mapped[str] = mapped_column(String(256), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class OltProfile(Base):
    """The numbers a plan needs on an OLT, under one name."""

    __tablename__ = "olt_profiles"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_oltprofile_id"),
        UniqueConstraint("tenant_id", "name", name="uq_netctrl_oltprofile_name"),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant()
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    line_profile: Mapped[int] = mapped_column(Integer, nullable=False)
    service_profile: Mapped[int] = mapped_column(Integer, nullable=False)
    vlan: Mapped[int] = mapped_column(Integer, nullable=False)
    user_vlan: Mapped[int] = mapped_column(Integer, nullable=False)
    traffic_profile: Mapped[int] = mapped_column(Integer, nullable=False)
    retired_on: Mapped[date | None] = mapped_column(Date)


class WireguardPeer(Base):
    """One peer of a WireGuard interface on a router. It reaches the router
    only as a wished setting, planned and approved as any other."""

    __tablename__ = "wireguard_peers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_wgpeer_id"),
        UniqueConstraint(
            "tenant_id", "access_id", "name", name="uq_netctrl_wgpeer_once"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "access_id"],
            [f"{SCHEMA}.device_access.tenant_id", f"{SCHEMA}.device_access.id"],
            name="fk_netctrl_wgpeer_access",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant()
    access_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    #: The row's key on the router; letters, digits, dot, dash and underscore.
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    interface: Mapped[str] = mapped_column(String(64), nullable=False)
    public_key: Mapped[str] = mapped_column(String(64), nullable=False)
    allowed_address: Mapped[str] = mapped_column(String(300), nullable=False)
    endpoint_address: Mapped[str | None] = mapped_column(String(200))
    endpoint_port: Mapped[int | None] = mapped_column(Integer)
    keepalive_seconds: Mapped[int | None] = mapped_column(Integer)
    preshared_key_secret_sealed: Mapped[str | None] = mapped_column(Secret())
    key_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: ``draft``, ``on`` (wished on the router), ``off`` (wished away),
    #: ``rekey`` (wished on; the old row, with a cleared shared key, goes
    #: first) or ``back`` (wished on; off the router until put back).
    state: Mapped[str] = mapped_column(
        String(8), nullable=False, default="draft", server_default="draft"
    )
    #: Since when the router is not known to hold what is wished.
    unsettled_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SignInProfile(Base):
    """Sign-in limits for the logins of one kind of service. No speed: that is
    the plan's."""

    __tablename__ = "sign_in_profiles"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_signprofile_id"),
        UniqueConstraint("tenant_id", "name", name="uq_netctrl_signprofile_name"),
        UniqueConstraint(
            "tenant_id", "service_kind", name="uq_netctrl_signprofile_kind"
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant()
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    service_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    idle_timeout_seconds: Mapped[int | None] = mapped_column(Integer)
    simultaneous_use: Mapped[int | None] = mapped_column(Integer)
    server_group: Mapped[str | None] = mapped_column(String(64))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class DevicePreset(Base):
    """Named values for many customer devices behind one ACS."""

    __tablename__ = "device_presets"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_preset_id"),
        UniqueConstraint("tenant_id", "name", name="uq_netctrl_preset_name"),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant()
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    #: The ACS connection whose devices it is for.
    connection: Mapped[str] = mapped_column(String(160), nullable=False)
    #: Only devices holding this value at this path; empty: every one.
    match_path: Mapped[str | None] = mapped_column(String(256))
    match_value: Mapped[str | None] = mapped_column(String(120))
    parameters: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft", server_default="draft"
    )
    asked_by: Mapped[str | None] = mapped_column(String(200))
    rollout_id: Mapped[uuid.UUID | None] = mapped_column()
    retired_on: Mapped[date | None] = mapped_column(Date)


class DevicePresetDevice(Base):
    """One device a preset was compared with."""

    __tablename__ = "device_preset_devices"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_presetdev_id"),
        UniqueConstraint(
            "tenant_id", "preset_id", "access_id", name="uq_netctrl_presetdev_once"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "preset_id"],
            [f"{SCHEMA}.device_presets.tenant_id", f"{SCHEMA}.device_presets.id"],
            name="fk_netctrl_presetdev_preset",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "access_id"],
            [f"{SCHEMA}.device_access.tenant_id", f"{SCHEMA}.device_access.id"],
            name="fk_netctrl_presetdev_access",
            ondelete="CASCADE",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant()
    preset_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    access_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    device_ref: Mapped[str] = mapped_column(String(120), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)


class DeviceCustodyEvent(Base):
    """One move of a device's custody, written where it moves."""

    __tablename__ = "device_custody_events"
    __table_args__ = (
        Index("ix_netctrl_custody_events_device", "tenant_id", "access_id", "at"),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    # first of the record's own fields: it names the row
    device_ref: Mapped[str] = mapped_column(String(120), nullable=False)
    #: The record it was about; it stays when that record goes.
    access_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    was: Mapped[str] = mapped_column(String(16), nullable=False)
    became: Mapped[str] = mapped_column(String(16), nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: A person, or the job that did it.
    by_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    why: Mapped[str | None] = mapped_column(String(240))
    #: The service it was taken from or went to.
    whose: Mapped[str | None] = mapped_column(String(200))


DEVICE_MODELS = (
    DeviceCustodyEvent,
    MessagePageRule,
    DeviceFirmware,
    OltProfile,
    DeviceAccess,
    DeviceSecret,
    DeviceSection,
    DeviceRollout,
    DeviceChange,
    DeviceRestart,
    DevicePreset,
    DevicePresetDevice,
    WireguardPeer,
    SignInProfile,
)


class ConfigCopy(Base):
    """A configuration as it was when it last changed."""

    __tablename__ = "config_copies"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_copies_id"),
        ForeignKeyConstraint(
            ["tenant_id", "access_id"],
            [f"{SCHEMA}.device_access.tenant_id", f"{SCHEMA}.device_access.id"],
            name="fk_netctrl_copies_access",
            ondelete="RESTRICT",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant()
    access_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    #: The sealed content's name in the integrator.
    kept_ref: Mapped[str] = mapped_column(String(40), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    line_count: Mapped[int] = mapped_column(Integer, nullable=False)
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ConfigLine(Base):
    """One line as it may be shown; a secret one says only that."""

    __tablename__ = "config_lines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_lines_id"),
        ForeignKeyConstraint(
            ["tenant_id", "copy_id"],
            [f"{SCHEMA}.config_copies.tenant_id", f"{SCHEMA}.config_copies.id"],
            name="fk_netctrl_lines_copy",
            ondelete="RESTRICT",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant()
    copy_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    line: Mapped[str] = mapped_column(String(2000), nullable=False)


class ConfigComparison(Base):
    """Two configurations of one device compared."""

    __tablename__ = "config_comparisons"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_comparisons_id"),
        ForeignKeyConstraint(
            ["tenant_id", "newer_id"],
            [f"{SCHEMA}.config_copies.tenant_id", f"{SCHEMA}.config_copies.id"],
            name="fk_netctrl_comparisons_newer",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "older_id"],
            [f"{SCHEMA}.config_copies.tenant_id", f"{SCHEMA}.config_copies.id"],
            name="fk_netctrl_comparisons_older",
            ondelete="RESTRICT",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant()
    newer_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    older_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    differences: Mapped[int] = mapped_column(Integer, nullable=False)
    made_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ConfigComparisonLine(Base):
    """One line of a comparison."""

    __tablename__ = "config_comparison_lines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_compared_id"),
        ForeignKeyConstraint(
            ["tenant_id", "comparison_id"],
            [
                f"{SCHEMA}.config_comparisons.tenant_id",
                f"{SCHEMA}.config_comparisons.id",
            ],
            name="fk_netctrl_compared_comparison",
            ondelete="RESTRICT",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant()
    comparison_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    mark: Mapped[str] = mapped_column(String(16), nullable=False)
    line: Mapped[str] = mapped_column(String(2000), nullable=False)


class ConfigDownload(Base):
    """Somebody took a configuration with its secrets: who, when and why."""

    __tablename__ = "config_downloads"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_downloads_id"),
        ForeignKeyConstraint(
            ["tenant_id", "access_id"],
            [f"{SCHEMA}.device_access.tenant_id", f"{SCHEMA}.device_access.id"],
            name="fk_netctrl_downloads_access",
            ondelete="RESTRICT",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant()
    access_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    copy_taken_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    downloaded_by: Mapped[str] = mapped_column(String(200), nullable=False)
    downloaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    reason: Mapped[str] = mapped_column(String(500), nullable=False)


class SendPolicy(Base):
    """What is sent to one sign-in server. No row: nothing is."""

    __tablename__ = "send_policies"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_send_id"),
        UniqueConstraint("tenant_id", "connection", name="uq_netctrl_send_connection"),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant()
    connection: Mapped[str] = mapped_column(String(160), nullable=False)
    #: The connection it was made by choosing; empty: kept by name only.
    connection_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    #: ``nothing``, ``back`` (only put back on), ``chosen`` or ``all``.
    mode: Mapped[str] = mapped_column(
        String(8), nullable=False, default="nothing", server_default="nothing"
    )
    #: No other program writes this server: a new login is sent without being
    #: taken over. The connection has to say the same (``unmarked_logins``).
    only_writer: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    #: Non-payment may switch off.
    unpaid_off: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    unpaid_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stopped_why: Mapped[str | None] = mapped_column(String(120))
    #: Logins switched off from here that wait to be put back on.
    waiting_back: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    waiting_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Failures in a row.
    failures: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    #: The names and addresses the sign-in server accepts, as last read (JSON).
    clients: Mapped[str | None] = mapped_column(Text)
    clients_read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LoginMove(Base):
    """Every login taken to one sign-in server, a group at each run, until it
    is done, stopped or turned back. The logins it took name it."""

    __tablename__ = "login_moves"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_login_moves_id"),
        Index(
            "uq_netctrl_one_login_move",
            "tenant_id",
            unique=True,
            postgresql_where=text("state IN ('moving', 'turning_back')"),
            sqlite_where=text("state IN ('moving', 'turning_back')"),
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    to_connection: Mapped[str] = mapped_column(String(160), nullable=False)
    state: Mapped[LoginMoveState] = mapped_column(
        _words(LoginMoveState), nullable=False
    )
    started_by: Mapped[str] = mapped_column(String(200), nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AcsCallIn(Base):
    """A customer device's first call to the management server."""

    __tablename__ = "acs_call_ins"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netctrl_acs_call_ins_id"),
        UniqueConstraint(
            "tenant_id", "connection", "remote_ref", name="uq_netctrl_call_in"
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    connection: Mapped[str] = mapped_column(String(160), nullable=False)
    #: The device's id on the management server.
    remote_ref: Mapped[str] = mapped_column(String(256), nullable=False)
    serial_number: Mapped[str] = mapped_column(String(128), nullable=False)
    maker: Mapped[str | None] = mapped_column(String(128))
    device_model: Mapped[str | None] = mapped_column(String(128))
    registered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    state: Mapped[CallInState] = mapped_column(_words(CallInState), nullable=False)


ALL_MODELS = (
    AcsCallIn,
    LoginMove,
    Command,
    CommandEvent,
    Dispatch,
    ExecutionEvidenceRow,
    ReconciliationRun,
    *DEVICE_MODELS,
    ConfigCopy,
    ConfigLine,
    ConfigComparison,
    ConfigComparisonLine,
    ConfigDownload,
    SendPolicy,
)
TENANT_TABLES = tuple(model.__tablename__ for model in ALL_MODELS)


# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

table_words.say(
    CommandEvent,
    written_by=("dotmac_network_control.service:_event",),
    shown=False,
)

table_words.say(
    Dispatch,
    written_by=("dotmac_network_control.service:mark_dispatched",),
    shown=False,
)

table_words.say(
    ExecutionEvidenceRow,
    written_by=("dotmac_network_control.service:record_execution_observation",),
    shown=False,
)

table_words.say(
    ReconciliationRun,
    written_by=("dotmac_network_control.service:reconcile_command",),
    shown=False,
)

__all__ = [
    "MessagePageRule",
    "ALL_MODELS",
    "ChangeStatus",
    "ConfigComparison",
    "ConfigComparisonLine",
    "ConfigCopy",
    "ConfigDownload",
    "ConfigLine",
    "Custody",
    "DeviceAccess",
    "DeviceFirmware",
    "SignInProfile",
    "WireguardPeer",
    "DevicePreset",
    "DevicePresetDevice",
    "DeviceSecret",
    "OltProfile",
    "DeviceChange",
    "DeviceRestart",
    "DeviceRollout",
    "DeviceSection",
    "RolloutStatus",
    "SendPolicy",
    "SignIns",
    "Command",
    "CommandEvent",
    "Dispatch",
    "ExecutionEvidenceRow",
    "OPEN_STATES",
    "ReconciliationRun",
    "SCHEMA",
    "TENANT_TABLES",
]


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        DeviceAccess,
        "move_id",
        reference(
            "Move",
            why=(
                "The run that took this login to another sign-in server; taking that "
                "run back finds its logins by it. No database key."
            ),
        ),
    ),
    (
        DevicePreset,
        "rollout_id",
        reference(
            "Group change",
            why=(
                "The group change that sends this setup; stopping the setup stops it."
                " No database key."
            ),
        ),
    ),
    (
        DeviceSecret,
        "given_account",
        reference(
            "Account",
            why=(
                "The customer account the device was with when its customer gave the "
                "value: with another account it is not sent. No database key."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

table_words.say(
    Command,
    written_by=("dotmac_network_control.service:request_command",),
    shown=False,
    goes=(
        "with the organisation; no program removes a command, and one with "
        "events cannot be removed: the events refuse it"
    ),
)
