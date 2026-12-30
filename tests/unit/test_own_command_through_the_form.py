"""A record its module makes and changes by its own command, through the forms
the resource declares: the accounts of the ledger, on their real tables."""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Mapping

import dotmac_accounting.manifest  # noqa: F401 - declares the resource
import pytest
from dotmac_accounting.contracts import AccountClass, CreateAccountCategory
from dotmac_accounting.models import Account
from dotmac_accounting.service import create_account_category
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.doctype_resource import Resource, resource_of
from dotmac_kernel.lists import FieldErrors, ListContext
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tests.unit.test_accounting_draft_void import NOW, TENANT
from tests.unit.test_accounting_maintenance import db as _db


@pytest.fixture
def db() -> Iterator[Session]:
    yield from _db.__wrapped__()


def _asked(db: Session, code: str) -> tuple[ListContext, dict[str, object]]:
    category = create_account_category(
        db,
        scope=TenantScope(TENANT),
        command=CreateAccountCategory("a", "Assets", AccountClass.ASSET),
    )
    ctx = ListContext(
        db,
        TENANT,
        None,
        str(uuid.uuid4()),
        NOW,
        permissions=frozenset(
            {"accounting.account.read", "accounting.account_category.read"}
        ),
        audience=STAFF,
    )
    return ctx, {
        "code": code,
        "name": "Petty cash",
        "kind": "POSTING",
        "normal_balance": "DEBIT",
        "category_id": category.id,
    }


def _accounts() -> Resource:
    found = resource_of("accounting.account")
    assert found is not None
    return found


def _made(ctx: ListContext, values: Mapping[str, object]) -> uuid.UUID:
    form = _accounts().kind.create
    assert form is not None
    made = form.run(ctx, values)
    assert isinstance(made, uuid.UUID)
    return made


def test_the_modules_own_command_makes_and_changes_the_record(db: Session) -> None:
    ctx, values = _asked(db, "1900")
    made = _made(ctx, values)
    assert db.get_one(Account, made).name == "Petty cash"
    change = _accounts().kind.change
    assert change is not None
    change.run(ctx, made, {"name": "Cash box"})
    db.expire_all()
    changed = db.get_one(Account, made)
    assert (changed.code, changed.name) == ("1900", "Cash box")


def test_what_is_left_out_is_refused_and_nothing_is_made(db: Session) -> None:
    ctx, values = _asked(db, "1900")
    with pytest.raises(FieldErrors) as said:
        _made(ctx, {**values, "name": " "})
    assert set(said.value.errors) == {"name"}
    assert db.scalar(select(func.count()).select_from(Account)) == 0
