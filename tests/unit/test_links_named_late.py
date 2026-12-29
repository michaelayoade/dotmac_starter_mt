"""D-1850: a link declared before its module was imported finds the data.
Written, not run."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_billing.manifest import module as billing
from dotmac_kernel.datasets import named_data


@pytest.mark.parametrize(
    ("said", "meant"),
    [
        ("billing.billing_account", "billing.account"),
        ("billing.billing_invoice", "billing.invoice"),
    ],
)
def test_module_and_kind_finds_the_kinds_data(said: str, meant: str) -> None:
    found = named_data(said, billing.datasets)
    assert found is not None and found.code == meant


def test_another_modules_name_finds_nothing() -> None:
    assert named_data("sales.billing_account", billing.datasets) is None
    assert named_data("billing.nothing", (SimpleNamespace(code="x.y"),)) is None  # type: ignore[arg-type]
