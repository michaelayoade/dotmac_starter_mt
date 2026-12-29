"""The status of a kind with steps and no history changes by its steps only
(written new from the rules, not run). One case for each kind."""

from __future__ import annotations

import pytest
from dotmac_customers.manifest import module as customers
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.audit_record import (
    StatusByAction,
    _moved,
    _steps_by_action,
    acting,
    as_one_line,
    status_judged,
)
from dotmac_kernel.doctype import kind_of
from dotmac_network_control.manifest import module as network
from dotmac_network_control.models import (
    DeviceAccess,
    DeviceChange,
    DeviceRollout,
)
from dotmac_people.manifest import module as people
from dotmac_people.records import RotaShift
from dotmac_surveys.manifest import module as surveys
from dotmac_surveys.models import SurveyInvitation
from dotmac_surveys.screens import invitations  # noqa: F401  (declares the kind)
from sqlalchemy import create_engine, update
from sqlalchemy.orm import Session

# (model, module, step, cause, from, to, a status the step does not give)
_KINDS = (
    (
        SurveyInvitation,
        surveys,
        "expired",
        "link_ended",
        "pending",
        "expired",
        "completed",
    ),
    (
        CustomerAccount,
        customers,
        "set_suspended",
        "account_step",
        "new",
        "suspended",
        "closed",
    ),
    (
        DeviceAccess,
        network,
        "taken_off",
        "network_run",
        "ok",
        "off_service",
        "clearing",
    ),
    (DeviceChange, network, "sent", "network_run", "approved", "waiting", "done"),
    (
        DeviceRollout,
        network,
        "stopped_by_system",
        "network_run",
        "running",
        "stopped",
        "done",
    ),
)


@pytest.mark.parametrize(
    ("model", "module", "step", "cause", "was", "now", "other"),
    _KINDS,
    ids=[model.__name__ for model, *_ in _KINDS],
)
def test_a_bare_write_is_refused_and_the_step_passes(
    model: type,
    module: object,
    step: str,
    cause: str,
    was: str,
    now: str,
    other: str,
) -> None:
    table = model.__table__  # type: ignore[attr-defined]
    kind = kind_of(table)
    assert kind is not None and status_judged(table)
    column = table.c[kind.lifecycle.column]
    with pytest.raises(StatusByAction):
        _moved(table, column, was, now)
    with acting(Session(), module, model, step, cause=cause):  # type: ignore[arg-type]
        _moved(table, column, was, now)
    with _steps_by_action([table]):
        _moved(table, column, was, now)
        # D-1222: a command holding the table open passes only the step inside it
        with acting(Session(), module, model, step):  # type: ignore[arg-type]
            with pytest.raises(StatusByAction):
                _moved(table, column, was, other)


def test_a_one_line_update_inside_acting_is_refused_in_an_open_command() -> None:
    """One line holds no values, so no step can be judged: naming the status is
    refused, also where the command holds the table and a step is named."""
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_people": None}},
    )
    RotaShift.__table__.create(engine)
    with Session(engine) as db, _steps_by_action([RotaShift.__table__]):
        with acting(db, people, RotaShift, "publish"):
            with pytest.raises(
                StatusByAction, match="Status changes by its actions only"
            ):
                db.execute(as_one_line(update(RotaShift).values(status="cancelled")))
    engine.dispose()
