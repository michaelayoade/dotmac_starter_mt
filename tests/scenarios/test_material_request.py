"""Materials are asked for and approved, issued by the job after the set wait,
the rest asked to be bought, and a part given back: by one storekeeper.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from uuid import UUID

import pytest
from dotmac_inventory import notices, requests
from dotmac_inventory import settings as stock_settings
from dotmac_inventory.models import MaterialRequest, StockDocument
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.doctype_resource import save
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import planted, together
from dotmac_kernel.testing.kind_conformance import World
from dotmac_procurement.models import PurchaseRequisition, PurchaseRequisitionLine
from sqlalchemy import select

from tests.scenarios import roles
from tests.scenarios.books import open_books
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP, of
from tests.scenarios.test_equipment_is_installed import _receive, stock_setup_hired
from tests.scenarios.test_stock_transfer import _held_at


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


class _AnHourOn(datetime):
    """The clock of a job that runs after the wait has passed."""

    @classmethod
    def now(cls, tz=None):  # type: ignore[no-untyped-def]
        return datetime.now(tz) + timedelta(minutes=61)


def _documents(ctx: ListContext, movement: str, status: str) -> list[StockDocument]:
    return list(
        ctx.db.scalars(
            select(StockDocument).where(
                StockDocument.tenant_id == ctx.tenant_id,
                StockDocument.movement == movement,
                StockDocument.status == status,
            )
        )
    )


def _quantity(ctx: ListContext, document: UUID, quantity: str, key: str) -> None:
    """The store types what came on the draft's one line, as its page saves it."""
    item = kind("stock_movement")
    (line,) = item.lines
    row = ctx.db.scalars(
        select(line.model).where(
            line.model.tenant_id == ctx.tenant_id, line.model.document == document
        )
    ).one()
    head_seen = item.kind.declared.spec.version.read(ctx, str(document))
    seen = line.kind.declared.spec.version.read(ctx, str(row.id))
    typed = {"id": str(row.id), "version": seen, "quantity": quantity}
    save(
        ctx,
        item,
        str(document),
        {},
        {line.model.__kind__.code: [typed]},
        head_seen,
        key=key,
    )


@pytest.mark.journey("E35")
@pytest.mark.journey("J56")
def test_materials_are_asked_for(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    stock_setup_hired(cast, held, f"{key}:stock")
    with cast.staff("setup", of(roles.STOCK_SETUP)) as ctx:
        upsert_by_key(
            ctx.db,
            stock_settings.ISSUE_AFTER_HOURS.domain,
            stock_settings.ISSUE_AFTER_HOURS.key,
            "1",
            tenant_id=ctx.tenant_id,
        )
    with cast.acting("store", "stores") as ctx:
        _receive(ctx, held, f"{key}:receive")

    # 1. five are asked for, two are in the store: the issue of two is prepared
    with cast.acting("store", "stores") as ctx:
        today = ctx.now.date().isoformat()
        make(
            ctx,
            held,
            f"{key}:request",
            "request",
            "material_request",
            given={
                "warehouse": held.ids["warehouse"],
                "to_warehouse": "",
                "visit_id": "",
                "project_id": "",
                "needed_by": today,
            },
            lines={
                "material_request_line": [{"item": held.ids["item"], "quantity": "5"}]
            },
        )
    request = UUID(held.ids["request"])
    for step in ("submit", "approve"):
        with cast.acting("store", "stores") as ctx:
            act(ctx, held, f"{key}:{step}", "request", "material_request", step)

    # 2. the store confirms it; the job books it only after the set hour
    with cast.acting("store", "stores") as ctx:
        (draft,) = _documents(ctx, "issue", "draft")
        issue = draft.id
        carry_out(ctx, StockDocument, "confirm", issue, key=f"{key}:confirm")
    cast.run_job("inventory", "inventory.match_requests")
    with cast.acting("store", "stores") as ctx:
        assert _held_at(ctx, held, "warehouse") == 2, "booked before the wait was over"
    with planted(requests, "datetime", _AnHourOn):
        cast.run_job("inventory", "inventory.match_requests")
    with cast.acting("store", "stores") as ctx:
        assert _held_at(ctx, held, "warehouse") == 0, "the job did not book the issue"
        row = ctx.db.get(MaterialRequest, request)
        assert str(row.status) == "approved", f"three are still owed: {row.status}"

    # 3. what is short is asked to be bought, once
    bought = {
        "asked": {
            "procurement.purchase_request.create": {
                "requested_on": today,
                "justification": "The store is short",
                "currency_code": "NGN",
            }
        }
    }
    with cast.acting("store", "stores") as ctx:
        carry_out(
            ctx,
            MaterialRequest,
            "ask_to_buy",
            request,
            key=f"{key}:buy",
            values=bought,
        )
    # it has been asked already
    # today this ends in ActionFailed: the create lets ContractError out
    with pytest.raises(ActionRefused) as said:
        with cast.acting("store", "stores") as ctx:
            carry_out(
                ctx,
                MaterialRequest,
                "ask_to_buy",
                request,
                key=f"{key}:buy-again",
                values=bought,
            )
    assert said.value.word is not None
    assert "asked to be bought" in said.value.word.default
    with cast.acting("store", "stores") as ctx:
        asked = ctx.db.scalars(
            select(PurchaseRequisition).where(
                PurchaseRequisition.tenant_id == ctx.tenant_id,
                PurchaseRequisition.material_request_id == request,
            )
        ).one()
        short = ctx.db.scalars(
            select(PurchaseRequisitionLine.quantity).where(
                PurchaseRequisitionLine.tenant_id == ctx.tenant_id,
                PurchaseRequisitionLine.requisition_id == asked.id,
            )
        ).all()
        assert list(short) == [3], f"not what is short: {short}"

    # 4. one of the two comes back; more than went out is refused
    with cast.acting("store", "stores") as ctx:
        carry_out(ctx, MaterialRequest, "return_to_store", request, key=f"{key}:return")
    with cast.acting("store", "stores") as ctx:
        (back,) = _documents(ctx, "receipt", "draft")
        receipt = back.id
    # only two went out
    with pytest.raises(ConflictError, match=r"More than was asked or issued\."):
        with cast.acting("store", "stores") as ctx:
            _quantity(ctx, receipt, "3", f"{key}:too-many")
            carry_out(ctx, StockDocument, "book", receipt, key=f"{key}:book-three")
    with cast.acting("store", "stores") as ctx:
        _quantity(ctx, receipt, "1", f"{key}:one")
        carry_out(ctx, StockDocument, "book", receipt, key=f"{key}:book-one")
    with cast.acting("store", "stores") as ctx:
        assert _held_at(ctx, held, "warehouse") == 1, "the part did not come back"


def _date(ctx: ListContext, document: UUID, day: str, key: str) -> None:
    """The store changes the date of the prepared issue, as its page saves it."""
    item = kind("stock_movement")
    seen = item.kind.declared.spec.version.read(ctx, str(document))
    save(ctx, item, str(document), {"happened_on": day}, {}, seen, key=key)


def test_an_issue_dated_ahead_waits_and_a_refused_one_says_why(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    stock_setup_hired(cast, held, f"{key}:stock")
    with cast.staff("setup", of(roles.STOCK_SETUP)) as ctx:
        upsert_by_key(
            ctx.db,
            stock_settings.ISSUE_AFTER_HOURS.domain,
            stock_settings.ISSUE_AFTER_HOURS.key,
            "1",
            tenant_id=ctx.tenant_id,
        )
    with cast.acting("store", "stores") as ctx:
        _receive(ctx, held, f"{key}:receive")
        today = ctx.now.date()
        make(
            ctx,
            held,
            f"{key}:request",
            "request",
            "material_request",
            given={
                "warehouse": held.ids["warehouse"],
                "to_warehouse": "",
                "visit_id": "",
                "project_id": "",
                "needed_by": today.isoformat(),
            },
            lines={
                "material_request_line": [{"item": held.ids["item"], "quantity": "2"}]
            },
        )
    for step in ("submit", "approve"):
        with cast.acting("store", "stores") as ctx:
            act(ctx, held, f"{key}:{step}", "request", "material_request", step)
    with cast.acting("store", "stores") as ctx:
        (draft,) = _documents(ctx, "issue", "draft")
        issue = draft.id
        _date(ctx, issue, (today + timedelta(days=7)).isoformat(), f"{key}:ahead")
        carry_out(ctx, StockDocument, "confirm", issue, key=f"{key}:confirm")
    with planted(requests, "datetime", _AnHourOn):
        cast.run_job("inventory", "inventory.match_requests")
    with cast.acting("store", "stores") as ctx:
        assert _held_at(ctx, held, "warehouse") == 2, "booked before its day"
        _date(ctx, issue, today.isoformat(), f"{key}:today")

    def refusing(*_: object, **__: object) -> None:
        raise ConflictError("The month is closed.")

    with planted(requests, "datetime", _AnHourOn):
        with planted(requests, "carry_out", refusing):
            cast.run_job("inventory", "inventory.match_requests")
    with cast.acting("store", "stores") as ctx:
        assert ctx.db.get(StockDocument, issue).refused_why == "The month is closed."
        request = UUID(held.ids["request"])
        scope = TenantScope(ctx.tenant_id)
        said = requests.waiting_column(ctx.db, scope, [request], None)
        assert said == {request: "Not booked: The month is closed."}
        carry_out(ctx, StockDocument, "confirm", issue, key=f"{key}:again")
        assert ctx.db.get(StockDocument, issue).refused_why is None


def test_what_was_short_is_prepared_when_it_has_arrived(cast: Cast) -> None:
    """The goods come by a road that tells nobody (a delivery accepted on its own
    record): stood in for by the press's own preparing being switched off while
    they are booked. The job prepares the one issue, and says once that a
    cancelled one has its stock again."""
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    stock_setup_hired(cast, held, f"{key}:stock")
    with cast.acting("store", "stores") as ctx:
        today = ctx.now.date().isoformat()
        make(
            ctx,
            held,
            f"{key}:request",
            "request",
            "material_request",
            given={
                "warehouse": held.ids["warehouse"],
                "to_warehouse": "",
                "visit_id": "",
                "project_id": "",
                "needed_by": today,
            },
            lines={
                "material_request_line": [{"item": held.ids["item"], "quantity": "1"}]
            },
        )
    for step in ("submit", "approve"):
        with cast.acting("store", "stores") as ctx:
            act(ctx, held, f"{key}:{step}", "request", "material_request", step)
    with cast.acting("store", "stores") as ctx:
        assert not _documents(ctx, "issue", "draft"), "prepared with an empty store"
        with planted(requests, "prepare_issue", lambda *_: None):
            _receive(ctx, held, f"{key}:receive")
        assert not _documents(ctx, "issue", "draft"), "not the road that tells nobody"

    for _ in range(2):
        cast.run_job("inventory", "inventory.match_requests")
    with cast.acting("store", "stores") as ctx:
        (draft,) = _documents(ctx, "issue", "draft")
        carry_out(
            ctx,
            StockDocument,
            "cancel",
            draft.id,
            key=f"{key}:cancel",
            reason="Not to be issued from this delivery",
        )
    told: set[str] = set()

    def heard(*_: object, **said: object) -> int:
        told.add(str(said["key"]))
        return 1

    with planted(notices, "raise_notice", heard):
        cast.run_job("inventory", "inventory.match_requests")
    assert not told, "said to have arrived with nothing arrived since"
    with cast.acting("store", "stores") as ctx:
        with planted(requests, "prepare_issue", lambda *_: None):
            _receive(ctx, held, f"{key}:receive-again")
    with planted(notices, "raise_notice", heard):
        for _ in range(2):
            cast.run_job("inventory", "inventory.match_requests")
    with cast.acting("store", "stores") as ctx:
        assert not _documents(ctx, "issue", "draft"), "a cancelled one prepared again"
    assert len(told) == 1, f"not told once: {told}"


@pytest.mark.parametrize("pass_held", [False, True], ids=["a press", "the job"])
def test_two_at_once_prepare_one_issue(cast: Cast, pass_held: bool) -> None:
    """The second asks while the first has drafted and not yet saved: a press
    waits and then finds the draft, the job passes the request over."""
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    stock_setup_hired(cast, held, f"{key}:stock")
    with cast.acting("store", "stores") as ctx:
        make(
            ctx,
            held,
            f"{key}:request",
            "request",
            "material_request",
            given={
                "warehouse": held.ids["warehouse"],
                "to_warehouse": "",
                "visit_id": "",
                "project_id": "",
                "needed_by": ctx.now.date().isoformat(),
            },
            lines={
                "material_request_line": [{"item": held.ids["item"], "quantity": "1"}]
            },
        )
    for step in ("submit", "approve"):
        with cast.acting("store", "stores") as ctx:
            act(ctx, held, f"{key}:{step}", "request", "material_request", step)
    with cast.acting("store", "stores") as ctx:
        with planted(requests, "prepare_issue", lambda *_: None):
            _receive(ctx, held, f"{key}:receive")
    request = UUID(held.ids["request"])

    def prepare(passing: bool) -> UUID | None:
        with cast.acting("store", "stores") as ctx:
            row = ctx.db.get(MaterialRequest, request)
            return requests.prepare_issue(ctx, row, pass_held=passing)

    first, second, waited = together(
        lambda: prepare(False),
        lambda: prepare(pass_held),
        at="_draft",
        of=requests,
    )
    assert first.error is None and second.error is None, (first.error, second.error)
    assert first.value is not None and second.value is None
    assert waited is not pass_held
    with cast.acting("store", "stores") as ctx:
        assert len(_documents(ctx, "issue", "draft")) == 1
