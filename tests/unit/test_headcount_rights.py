"""Counting the staff and confirming the count are two rights. Not run."""

from __future__ import annotations

from dotmac_compliance_reporting.manifest import module
from dotmac_kernel import doctype_resource
from dotmac_kernel.lists import rights_of

_COUNT = "compliance_reporting.headcount.count"
_SHARE = "compliance_reporting.headcount.share"


def _asked() -> dict[str, set[str]]:
    assert module.code == "compliance_reporting"
    item = doctype_resource._RESOURCES["compliance_reporting.headcount"]
    return {
        a.code: set(rights_of(a.permission)) for a in item.kind.declared.spec.actions
    }


def test_the_count_right_confirms_nothing() -> None:
    asked = _asked()
    assert asked["share"] == asked["take_back"] == {_SHARE}


def test_the_share_right_counts_nothing() -> None:
    assert _asked()["create"] == {_COUNT}
    assert {_SHARE} <= {p.code for p in module.permissions}
