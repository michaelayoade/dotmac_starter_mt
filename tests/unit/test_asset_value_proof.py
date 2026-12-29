"""A value change says what it rests on; the company may switch that off."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_assets import proof
from dotmac_assets.settings import PROOF_NEEDED
from dotmac_kernel.exceptions import BadRequestError


def test_proof_is_asked_at_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    assert PROOF_NEEDED.default is True
    monkeypatch.setattr(proof, "resolve", lambda *a, **k: True)

    assert proof.proof_of(None, uuid4(), " INV-1 ") == "INV-1"  # type: ignore[arg-type]
    with pytest.raises(BadRequestError):
        proof.proof_of(None, uuid4(), "  ")  # type: ignore[arg-type]


def test_switched_off_none_is_fine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(proof, "resolve", lambda *a, **k: False)

    assert proof.proof_of(None, uuid4(), None) is None  # type: ignore[arg-type]
