"""An outsider adds files only in the statuses the kind names."""

from __future__ import annotations

import pytest
from dotmac_kernel.doctype import KindError, shown_to
from dotmac_kernel.web_surfaces import CUSTOMER


def test_an_outsider_needs_named_statuses() -> None:
    said = shown_to(CUSTOMER, fields=("name",), account="account_id", attaches=["open"])
    assert said.attaches == ("open",)
    with pytest.raises(KindError):
        shown_to(CUSTOMER, fields=("name",), account="account_id", attaches=True)
