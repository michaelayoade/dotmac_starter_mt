"""A row of "what may be sent" stands for a connection only while that one is
listed under the row's own name, which is what sending goes by."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_network_control import connections, sending
from dotmac_network_control.models import SendPolicy

HELD = uuid4()


def _row(**fields: object) -> SendPolicy:
    return SendPolicy(connection="one", **fields)


def test_a_chosen_connection_renamed_since_is_not_found() -> None:
    row = _row(connection_id=HELD)
    assert connections.of_row(row, {"one": HELD}) == HELD
    assert connections.of_row(row, {"renamed": HELD}) is None
    assert connections.of_row(row, {"one": uuid4(), "renamed": HELD}) is None


def test_a_row_kept_by_name_is_found_by_it() -> None:
    assert connections.of_row(_row(), {"one": HELD}) == HELD
    assert connections.of_row(_row(), {}) is None


def test_a_row_whose_name_another_connection_took_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = SendPolicy(connection="one", connection_id=HELD, tenant_id=uuid4())
    monkeypatch.setattr(sending, "_row", lambda *_: row)
    now_listed = {"one": HELD}
    monkeypatch.setattr(connections, "_listing", lambda: lambda *_: now_listed)
    assert sending.policy(None, row.tenant_id, "one") is row
    now_listed = {"one": uuid4(), "renamed": HELD}
    assert sending.policy(None, row.tenant_id, "one") is None
    # the row is still the one of that name: no second one is made
    assert sending.policy_made(None, row.tenant_id, "one") is row
