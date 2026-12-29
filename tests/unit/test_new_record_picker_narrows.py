"""On a new record's form, what a picker offers follows the record already chosen."""

from __future__ import annotations

from uuid import uuid4

from dotmac_kernel.lists import FormOptions
from dotmac_kernel.record_kind import _Links


def _links() -> _Links:
    return _Links("services", shares=(object, "customer_id"))


def test_it_narrows_once_the_customer_is_chosen() -> None:
    options, customer = _links(), uuid4()
    assert isinstance(options, FormOptions) and options.narrowed_by == "customer"
    for named in ("customer", "customer_id"):
        assert options.given({named: str(customer)}).only == {
            "customer_id": str(customer)
        }


def test_nothing_narrows_before_that_or_without_a_shared_column() -> None:
    options = _links()
    assert options.given({}) is options
    assert options.given({"customer": "not an id"}) is options
    assert _Links("services").narrowed_by == ""
