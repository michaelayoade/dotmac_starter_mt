"""The Users list says beside somebody's roles that their employment has ended
(A6). Said, never refused."""

from __future__ import annotations

import uuid

import pytest
from dotmac_staff_workspace.access import ended, users_list


def test_without_employment_records_nothing_is_said(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ended, "employment_road", lambda: None)
    assert not ended.employment_ended(None, uuid.uuid4(), uuid.uuid4())


def test_users_have_the_column_and_giving_asks_no_preview() -> None:
    assert "employment" in [c.key for c in users_list.USERS_CATALOGUE.columns]
    for action in users_list.USERS_LIST.actions:
        if action.code in ("give_role", "reactivate"):
            assert action.works_out is None
