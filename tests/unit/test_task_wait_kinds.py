"""Writing a task's waits again keeps what kind each one is."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_projects import conversation
from dotmac_projects.contracts import DependencyType


def test_a_kept_wait_keeps_its_kind_and_days() -> None:
    row = SimpleNamespace(
        depends_on_task_id=uuid4(), dependency_type="start_to_start", lag_days=2
    )
    kept = conversation._kept(row)  # type: ignore[arg-type]
    assert kept.dependency_type is DependencyType("start_to_start")
    assert kept.lag_days == 2
