"""The columns that remember a file under a signature or a replacement say that
they hold one. Written new, not run."""

from __future__ import annotations

from dotmac_accounting.models import MonthFileReplacement, MonthSignature
from dotmac_files.references import FILE_REFERENCE
from dotmac_tax.models import TaxReturnFileReplacement


def test_the_five_columns_hold_their_file() -> None:
    columns = [
        MonthSignature.__table__.c.files,
        MonthFileReplacement.__table__.c.file_id,
        MonthFileReplacement.__table__.c.by_file_id,
        TaxReturnFileReplacement.__table__.c.file_id,
        TaxReturnFileReplacement.__table__.c.by_file_id,
    ]
    assert all(column.info.get(FILE_REFERENCE) for column in columns)
