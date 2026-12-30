"""D-539: a closing that could not be asked is kept and said."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_remote_access import service


def test_a_refused_wish_is_said(monkeypatch: pytest.MonkeyPatch) -> None:
    def wish(*args: object, **kwargs: object) -> None:
        raise ValueError("made up")

    monkeypatch.setattr(service, "conflict_savepoint", lambda db: nullcontext())
    grant = SimpleNamespace(
        id=uuid4(), tenant_id=uuid4(), target_ref="x", expires_at=datetime.now(UTC)
    )
    said = service._shut(
        None,  # type: ignore[arg-type]
        grant,  # type: ignore[arg-type]
        SimpleNamespace(wish=wish),  # type: ignore[arg-type]
        "job",
        datetime.now(UTC),
    )
    assert said == service.SHUT_FAILED
