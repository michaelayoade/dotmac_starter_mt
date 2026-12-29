"""A kept report takes no audience on any road; closing it is always allowed.
Written new, not run.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_files import access
from dotmac_files.own import KEPT_FILES
from dotmac_kernel.testing.stand_ins import stand_in


def test_a_kept_report_is_shown_to_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    link = SimpleNamespace(marked_for="customer")
    monkeypatch.setattr(
        access, "_current_link", stand_in(access._current_link, lambda *_: link)
    )
    monkeypatch.setattr(access, "write_audit_event", lambda *a, **k: None)
    monkeypatch.setattr(
        access,
        "get_file",
        lambda *a, **k: SimpleNamespace(use_code=KEPT_FILES.use.code),
    )
    db: Any = SimpleNamespace(flush=lambda: None)

    def mark(audiences: tuple[str, ...]) -> None:
        access.mark_file_for(
            db,
            scope=SimpleNamespace(tenant_id=uuid.uuid4()),  # type: ignore[arg-type]
            record_type="work_orders.visit",
            record_id=uuid.uuid4(),
            file_id=uuid.uuid4(),
            audiences=audiences,
        )

    with pytest.raises(access.KeptReportStaysInside):
        mark(("customer", "reseller"))
    mark(())
    assert link.marked_for is None
