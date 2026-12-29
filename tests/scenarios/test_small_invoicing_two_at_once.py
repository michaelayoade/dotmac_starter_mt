"""One bank reference pressed by two at the same moment on the small invoicing
application: the second waits for the first, then is refused and books nothing.
Needs PostgreSQL: two sessions.

The receipt is made at its own function, past the page's answer, to hold the
first unsaved. Written new, not run.
"""

from __future__ import annotations

import contextvars
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_billing import money_buttons
from dotmac_billing.models import BillingAccount
from dotmac_billing.payment_import import PAYMENT_KIND
from dotmac_customers.models import CustomerAccount
from dotmac_imports import RowRejected
from dotmac_imports.kinds import ImportRecord, KindContext
from dotmac_kernel.audit_record import as_signed_in, set_audit_actor
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import select

from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.reference_road import (
    CLERK,
    HEAD,
    company_and_clerk,
    customer_after_use,
    receipts,
    said,
)
from tests.scenarios.selling import _account, _customer
from tests.scenarios.test_small_invoicing import small

_Press = Callable[[ListContext], None]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _typed(account: str) -> _Press:
    """ "Record a payment" behind the account's lock, as its button does."""

    def press(ctx: ListContext) -> None:
        money_buttons._lock(ctx, UUID(account))
        money_buttons.receive_by_hand(
            ctx,
            UUID(account),
            {
                "amount": "40000",
                "paid_on": ctx.now.date().isoformat(),
                "reference": "BANK-1",
                "paid_into": "not known",
                "invoice_number": "",
            },
        )

    return press


def _filed(account: str) -> _Press:
    """The same reference as one row of a payments file, another amount."""

    def press(ctx: ListContext) -> None:
        number = ctx.db.scalar(
            select(CustomerAccount.account_number)
            .join(BillingAccount, BillingAccount.customer_id == CustomerAccount.id)
            .where(BillingAccount.id == UUID(account))
        )
        row = {
            "account_number": number,
            "date": ctx.now.date().isoformat(),
            "amount": "45000",
            "reference": "BANK-1",
        }
        PAYMENT_KIND.write(
            KindContext(
                db=ctx.db,
                tenant_id=ctx.tenant_id,
                actor_id=UUID(ctx.actor_id),
                run_id=uuid4(),
                destination="",
                sheet="",
                choices={},
            ),
            ImportRecord(rows=(row,), row_numbers=(1,)),
        )

    return press


def _at_once(cast: Cast, first: _Press, second: _Press) -> Exception:
    """Both by the clerk from two sessions, the second while the first is
    unsaved: what the second was told."""
    told: list[Exception] = []
    with cast.acting(*CLERK) as walk:
        person, rights = walk.actor.id, walk.permissions

        @contextmanager
        def session() -> Iterator[ListContext]:
            with tenant_session(cast.engine, cast.organisation) as db:
                set_audit_actor(
                    db,
                    actor_type="user",
                    actor_id=str(person),
                    tenant_id=cast.organisation,
                )
                as_signed_in(db, db.get(Party, person))
                ctx = ListContext(
                    db,
                    cast.organisation,
                    SimpleNamespace(id=person),
                    str(person),
                    datetime.now(UTC),
                    rights,
                    audience=STAFF,
                )
                yield replace(ctx, key=uuid4().hex)

        def send() -> None:
            try:
                with session() as ctx:
                    second(ctx)
            except Exception as exc:  # the case reads it
                told.append(exc)

        context = contextvars.copy_context()
        worker = threading.Thread(target=context.run, args=(send,))
        with session() as ctx:
            first(ctx)
            worker.start()
            time.sleep(1.0)
            assert worker.is_alive(), "the second did not wait: the race is not real"
        worker.join(timeout=20)
        assert not worker.is_alive()
    (only,) = told  # none: both were booked
    return only


def _customers(cast: Cast, held: Held, key: str) -> tuple[str, str]:
    """Two billing accounts of two customers."""
    customer_after_use(cast, held, key)
    with cast.acting(*HEAD) as ctx:
        said(ctx, "billing", "company_charges_vat", "false")
    other = Held()
    other.ids.update(
        {name: held.ids[name] for name in ("area", "contract_type")},
    )
    with cast.acting("care", "agent") as ctx:
        _customer(ctx, other, f"{key}:other", area=other.ids["area"])
    with cast.acting(*CLERK) as ctx:
        _account(ctx, other, f"{key}:other-account")
    return held.ids["account_of_customer"], other.ids["account_of_customer"]


def test_one_customers_payment_typed_twice_at_once(cast: Cast) -> None:
    held = Held()
    company_and_clerk(cast)
    with small():
        mine, _ = _customers(cast, held, f"walk:{held.run}")
        told = _at_once(cast, _typed(mine), _typed(mine))
        assert isinstance(told, ActionRefused), told
        assert told.reason == "billing.money.reference_used"
        assert receipts(cast) == 1


def test_one_reference_typed_for_two_customers_at_once(cast: Cast) -> None:
    held = Held()
    company_and_clerk(cast)
    with small():
        mine, theirs = _customers(cast, held, f"walk:{held.run}")
        told = _at_once(cast, _typed(mine), _typed(theirs))
        assert isinstance(told, ActionRefused), told
        assert told.word is not None
        assert told.word.default.startswith(
            "A payment with this reference is already in: 40,000.00 NGN, "
        )
        assert receipts(cast) == 1


def test_one_reference_typed_and_imported_at_once(cast: Cast) -> None:
    held = Held()
    company_and_clerk(cast)
    with small("imports"):
        mine, theirs = _customers(cast, held, f"walk:{held.run}")
        told = _at_once(cast, _typed(mine), _filed(theirs))
        assert isinstance(told, RowRejected), told
        assert told.issue.message.startswith(
            "A payment with this reference is already in: 40,000.00 NGN, "
        )
        assert receipts(cast) == 1
