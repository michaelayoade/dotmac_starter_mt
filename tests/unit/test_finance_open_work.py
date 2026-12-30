"""What billing, accounting, banking and tax say is still open names tables and
columns that are there."""

from __future__ import annotations

import importlib
import re

import pytest
from dotmac_kernel.models import Base

_NAMED = re.compile(r"\bmod_[a-z_]+\.([a-z_0-9]+)")


@pytest.mark.parametrize("name", ["billing", "accounting", "banking", "tax"])
def test_every_open_row_reads_tables_of_the_module(name: str) -> None:
    manifest = importlib.import_module(f"dotmac_{name}.manifest").module
    importlib.import_module(f"dotmac_{name}.models")
    # billing's drafts stand beside its models; its link to customers first
    for extra in ("customer_accounts", "invoice_draft"):
        if name == "billing":
            importlib.import_module(f"dotmac_billing.{extra}")
    held = {
        t.name for t in Base.metadata.tables.values() if t.schema == manifest.db_schema
    }

    assert manifest.keeps_money and manifest.still_open
    for item in manifest.still_open:
        assert item.table in held, item.table
        for other in _NAMED.findall(item.where):
            assert other in held, other
