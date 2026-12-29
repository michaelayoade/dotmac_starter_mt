"""A record with steps and no history says why (D-1055). Written new, not run."""

from __future__ import annotations

import pytest
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.audit_columns import AuditColumnsError, audited, declaration_of
from dotmac_network_control.definitions import (
    DeviceAccess,
    DeviceChange,
    DeviceRollout,
)
from dotmac_surveys.models import SurveyInvitation
from sqlalchemy import Column, Integer, MetaData, String, Table


@pytest.mark.parametrize(
    "model",
    [SurveyInvitation, CustomerAccount, DeviceAccess, DeviceChange, DeviceRollout],
)
def test_history_is_off_and_the_record_says_why(model: type) -> None:
    said = declaration_of(model.__table__)  # type: ignore[attr-defined]
    assert said is not None and not said.record and said.because


def test_a_recorded_table_gives_no_reason() -> None:
    table = Table(
        "made_up_recorded",
        MetaData(),
        Column("id", Integer, primary_key=True),
        Column("name", String),
    )
    model = type("MadeUp", (), {"__table__": table})
    with pytest.raises(AuditColumnsError):
        audited(because="No history.")(model)
