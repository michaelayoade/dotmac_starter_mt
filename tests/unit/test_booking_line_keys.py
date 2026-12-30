"""A role line says what chooses among its accounts; an account line does not."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_kernel.booking import Line


def test_keys_belong_to_a_role_line_and_are_said_once() -> None:
    line = Line(role="revenue", credit=Decimal(1), keys=(("tax_code_id", "t"),))
    assert dict(line.keys) == {"tax_code_id": "t"}
    with pytest.raises(ValueError, match="role line"):
        Line(uuid4(), credit=Decimal(1), keys=(("a", "b"),))
    with pytest.raises(ValueError, match="said once"):
        Line(role="cash", debit=Decimal(1), keys=(("a", "1"), ("a", "2")))
