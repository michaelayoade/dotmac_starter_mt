"""A leaver's returned record is mailed only to who may open it (D-1033), and
the head of finance who may approve or reject a request may send it back
(D-1034). Written new, not run."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_expenses import leaver_returns, paid_notices
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_staff_workspace.packs import standard_pack


@pytest.mark.parametrize(
    ("what", "approve", "read"),
    [
        (
            leaver_returns.ADVANCE,
            "expenses.advances.approve",
            "expenses.advances.read",
        ),
        (leaver_returns.CLAIM, leaver_returns.KEEPER_RIGHT, "expenses.claims.read"),
    ],
)
def test_only_who_may_open_it_is_told(
    monkeypatch: pytest.MonkeyPatch, what: str, approve: str, read: str
) -> None:
    both, approver_only, reader_only = uuid4(), uuid4(), uuid4()
    holders = {approve: [both, approver_only], read: [both, reader_only]}
    told: list = []
    monkeypatch.setattr(paid_notices, "current_staff", lambda db, t, code: code)
    monkeypatch.setattr(
        paid_notices,
        "raise_notice",
        stand_in(
            paid_notices.raise_notice,
            lambda db, tenant, kind, **said: told.append(said.get("audiences")),
        ),
    )
    db = SimpleNamespace(
        begin_nested=nullcontext,
        execute=lambda code: [(person, "") for person in holders[code]],
    )

    paid_notices.tell_leaver_returned(db, uuid4(), what, uuid4(), uuid4(), "N-1", "key")

    assert told[0] == {"keeper": [both]}


def test_who_may_reject_a_request_may_send_it_back() -> None:
    head = next(r for r in standard_pack().roles if r.slug == "head_of_finance")

    assert "procurement.purchase_request.send_back" in head.rights
