"""Lines belong to their record: its readers see them, nobody else does."""

from __future__ import annotations

import pytest
from dotmac_accounting.models import FiscalPeriod, JournalLine
from dotmac_kernel.doctype import THROUGH_PARENT


@pytest.mark.parametrize(
    ("model", "right"),
    [
        (JournalLine, "accounting.journal.read"),
        (FiscalPeriod, "accounting.fiscal_year.read"),
    ],
)
def test_a_line_is_read_with_its_record(model: type, right: str) -> None:
    kind = model.__kind__  # type: ignore[attr-defined]
    assert kind.read == right
    # only ever over records the reader may see
    assert kind.sees == THROUGH_PARENT
