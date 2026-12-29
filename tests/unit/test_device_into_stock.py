"""Stock is asked only where it answers and the person may book it. Not run."""

from types import SimpleNamespace

import pytest
from dotmac_pon_access import definitions


@pytest.mark.parametrize(
    "stock,right,offered", [(None, True, False), (1, False, False), (1, True, True)]
)
def test_one_received_back_is_offered(monkeypatch, stock, right, offered) -> None:
    monkeypatch.setattr(definitions, "_stock", lambda: stock)
    ctx = SimpleNamespace(can=lambda code: right)
    assert definitions._books_stock(ctx) is offered
    assert definitions._books_no_stock(ctx) is not offered
