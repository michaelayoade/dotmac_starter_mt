"""A questionnaire is asked of staff, or of an outsider the kind is shown to."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel.datasets import STAFF
from dotmac_kernel.doctype import KindError
from dotmac_kernel.doctype_resource import AskedOf, _formed


def _model() -> type:
    kind = SimpleNamespace(
        code="visit",
        lifecycle=SimpleNamespace(actions=("x",)),
        shown=(SimpleNamespace(audience="customer"),),
    )
    return type("M", (), {"__kind__": kind})


def test_staff_or_a_shown_outsider_in_named_statuses() -> None:
    asked = AskedOf(("open",), lambda ctx, row: ("check", "visit:1"))
    assert _formed(_model(), {"customer": asked})
    assert _formed(_model(), {STAFF: asked})
    with pytest.raises(KindError):
        _formed(_model(), {"vendor": asked})
    with pytest.raises(KindError):
        _formed(_model(), {"customer": AskedOf((), asked.of)})
