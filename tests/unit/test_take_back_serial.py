"""Taking material back: a line with serial numbers goes whole, and whole is
kept as nothing. Written new, not run.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel.exceptions import DomainError
from dotmac_work_orders import field


def test_a_serial_line_is_taken_back_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    line = SimpleNamespace(quantity=Decimal(2), serial_numbers="A1, A2")

    class _Db:
        def scalar(self, _question: object) -> object:
            return line

        def flush(self) -> None:
            pass

    monkeypatch.setattr(field, "object_session", lambda _row: _Db())
    row: Any = SimpleNamespace(tenant_id=uuid.uuid4(), id=uuid.uuid4())

    def said(**values: str) -> Any:
        return SimpleNamespace(values={"material": "1", **values})

    with pytest.raises(DomainError):
        field.take_back(row, said(how_many="1"))
    assert line.quantity == 2
    field.take_back(row, said())
    assert line.quantity == 0
