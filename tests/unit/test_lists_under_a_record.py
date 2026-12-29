"""D-1847 and D-1843: what stands under a record that a person is shown, asked
by who isn't staff. The questions are built, never sent. Written, not run."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from dotmac_customers.manifest import module as customers
from dotmac_kernel import contributions
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.config import settings
from dotmac_kernel.dataset_query import DatasetQuery, QueryRefused, _ids_seen
from dotmac_kernel.datasets import OWN, Viewer, install_accounts
from dotmac_kernel.web_surfaces import CUSTOMER, INSTALLER, STAFF
from dotmac_sales.manifest import module as sales
from sqlalchemy import Column, MetaData, Table, Uuid, select

_DATA = (*customers.datasets, *sales.datasets)
_ACCOUNTS = Table("asked_under_accounts", MetaData(), Column("id", Uuid))


@pytest.fixture(autouse=True)
def _installed(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(settings, "session_hash_secret", "unit-test-" * 4)
    monkeypatch.setattr(contributions, "_datasets", _DATA)
    monkeypatch.setattr(contributions, "_active", {})
    install_accounts({CUSTOMER: lambda person: select(_ACCOUNTS.c.id)})
    yield
    install_accounts({})


def _reader(code: str) -> Any:
    return next(data.reader for data in _DATA if data.code == code)


def _viewer(audience: str) -> Viewer:
    return Viewer(uuid4(), lambda right: True, audience)


def _built(code: str, audience: str, under: UUID) -> Any:
    query = DatasetQuery(_viewer(audience), ("id",), {}, None, 1, under=str(under))
    return _reader(code).filtered_query(TenantScope(uuid4()), query).compile()


def test_the_lines_under_a_quote_are_narrowed_by_their_own_parent() -> None:
    quote = uuid4()
    found = _built("sales.quote_line", CUSTOMER, quote)
    assert "quote_id = " in str(found) and quote in found.params.values()
    # the quote itself must be theirs, in the same statement
    assert "quote_id IN" in str(found)


def test_staff_filter_by_the_field_and_not_by_this() -> None:
    with pytest.raises(QueryRefused, match="under a record"):
        _built("sales.quote_line", STAFF, uuid4())


def test_a_record_that_stands_alone_lists_nothing_under() -> None:
    with pytest.raises(QueryRefused, match="under a record"):
        _built("sales.quote", CUSTOMER, uuid4())


def test_the_parent_column_is_no_filter_of_theirs() -> None:
    query = DatasetQuery(
        _viewer(CUSTOMER), ("id",), {"quote_id": str(uuid4())}, None, 1
    )
    with pytest.raises(QueryRefused):
        _reader("sales.quote_line").filtered_query(TenantScope(uuid4()), query)


def test_a_cursor_belongs_to_one_parent() -> None:
    reader, scope = _reader("sales.quote_line"), TenantScope(uuid4())
    viewer = _viewer(CUSTOMER)
    asked = [
        DatasetQuery(viewer, ("id",), {}, None, 1, under=str(uuid4())) for _ in range(2)
    ]
    assert reader._binding(scope, asked[0]) != reader._binding(scope, asked[1])


@pytest.mark.parametrize("parent", ["quote", "customer"])
def test_an_outsider_sees_a_parent_by_what_is_shown_to_them(parent: str) -> None:
    """A second data object of the same records, for staff, doesn't hide them."""
    found = _ids_seen(parent, TenantScope(uuid4()), _viewer(CUSTOMER))
    assert found and len(found) == 1


@pytest.mark.parametrize("audience", [INSTALLER, OWN])
def test_a_parent_shown_to_nobody_of_the_audience_stays_unseen(audience: str) -> None:
    assert _ids_seen("customer", TenantScope(uuid4()), _viewer(audience)) is None


def test_who_lacks_the_right_sees_no_parent() -> None:
    viewer = Viewer(uuid4(), lambda right: False, CUSTOMER)
    assert _ids_seen("quote", TenantScope(uuid4()), viewer) is None


@pytest.mark.parametrize("parent", ["quote", "customer"])
def test_staff_are_asked_by_every_data_object(parent: str) -> None:
    found = _ids_seen(parent, TenantScope(uuid4()), _viewer(STAFF))
    assert found and len(found) == 2
