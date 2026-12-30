"""An outsider's figures: only where the kind has accounts for them."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel.doctype import KindError
from dotmac_kernel.doctype_resource import _figured


def _model(*shown: tuple[str, str]) -> type:
    kind = SimpleNamespace(
        code="thing",
        shown=tuple(SimpleNamespace(audience=a, account=c) for a, c in shown),
    )
    return type("M", (), {"__kind__": kind})


def test_figures_are_declared_only_for_who_has_accounts() -> None:
    works = {"customer": lambda ctx, accounts: None}
    assert _figured(_model(("customer", "account_id")), works)
    assert _figured(_model(), None) == {}
    with pytest.raises(KindError):
        _figured(_model(("customer", "")), works)
    with pytest.raises(KindError):
        _figured(_model(("own", "person_id")), {"own": works["customer"]})
