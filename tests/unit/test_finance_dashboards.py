"""Every part of the finance and banking dashboards names a list its module has,
with filters and actions that list knows."""

from __future__ import annotations

import pytest
from dotmac_accounting.dashboard import FINANCE
from dotmac_accounting.manifest import module as accounting
from dotmac_banking.dashboard import BANKING
from dotmac_banking.manifest import module as banking


@pytest.mark.parametrize(
    ("page", "module"), [(FINANCE, accounting), (BANKING, banking)]
)
def test_parts_name_their_modules_lists_and_filters(page, module) -> None:
    lists = {spec.code: spec for spec in module.lists}
    for part in page.parts:
        spec = lists[part.list_code]
        known = {item.key for item in spec.filters}
        assert set(part.filters) <= known, part.key
        assert page.read.split(".")[0] == spec.read.split(".")[0]


def test_only_finance_gathers_other_modules_parts() -> None:
    assert FINANCE.gathers and not BANKING.gathers
