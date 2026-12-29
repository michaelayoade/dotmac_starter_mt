"""One request from asking to giving out, over two installations: asked in Sub,
given out in ERP, each side on its own pages with hired people (J77, J56, E69).
Material is picked from the list of their stock; a message is once lost and once
sent twice; the one who asked takes it back, before and after part was given;
ERP is put back to yesterday and reads the list again. Written new, not run.

Stand-ins: the two installations are two companies of one database, each with
its own people, keys and connections; ERP calls the asking one "made_up_sub",
Sub calls the asked one "made_up_erp".
What one publishes is read with its key on its real list and served to the
other's real feed connector from this computer, unchanged. The connections are
set up in the walk, the secrets are made up, and the jobs are started by it.

Not proved by this: the envelope between the two (the wire rebuilds it),
another version or other modules at the far end, another clock, another secret
(both seal and hash with one).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from dotmac_integration import connections, copying, flows, local
from dotmac_integration.planes import installations
from dotmac_inventory import (
    stock_share,
    store_request_answer_share,
    store_request_share,
    store_request_taken,
)
from dotmac_inventory.models import (
    Item,
    MaterialRequest,
    OtherStock,
    OtherStockRow,
    RequestStatus,
    StockDocument,
    StoreRequest,
    StoreRequestAnswerShare,
    StoreRequestLine,
    StoreRequestStatus,
    Warehouse,
)
from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import create_engine, select, text

from tests.scenarios import other_app
from tests.scenarios.access import ADMIN
from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, act, make
from tests.scenarios.other_app import (
    connection_key,
    hashing_keys,
    keeping,
    reading,
    sealing,
)
from tests.scenarios.people import Cast, seen
from tests.scenarios.test_stock_read_by_the_other_app import _move

#: What each calls the other.
_SUB = "made_up_sub"
_ERP = "made_up_erp"
_BOSS = ("first administrator", "staff")
_STORE = ("storekeeper", "stores")
_PLANNER = ("planner", "planner")


@pytest.fixture
def both(world: World, database: dict[str, str]) -> Iterator[tuple[Cast, Cast]]:
    """``(sub, erp)``."""
    sub = Cast(world, database)
    erp = Cast(
        replace(
            world,
            organisation=world.other_organisation,
            other_organisation=world.organisation,
        ),
        database,
    )
    with sealing(sub), hashing_keys():
        yield sub, erp
    sub.close()
    erp.close()


@pytest.fixture
def yesterday(world: World, database: dict[str, str]) -> Iterator[Cast]:
    """ERP as it was before it took the request: another company, made as the
    kit makes its two, which gets the same store and item and nothing else."""
    company = uuid.uuid4()
    admin = create_engine(database["super"])
    with admin.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO tenants (id, name, slug, is_active) "
                "VALUES (:id, :slug, :slug, true)"
            ),
            {"id": company, "slug": f"kit-{company.hex[:12]}"},
        )
    admin.dispose()
    cast = Cast(replace(world, organisation=company), database)
    yield cast
    cast.close()


class _Wire:
    """One list: read from its owner with a key, served to the other side."""

    def __init__(self, owner: Cast, resource: str, key: str, to: Any) -> None:
        self.owner, self.resource, self.key = owner, resource, key
        self.theirs, self._read = to
        self.cursor: str | None = None

    def carry(self, outcome: str = "read") -> None:
        """What changed goes over, and is read there."""
        with reading(self.owner, self.resource, self.key) as reader:
            reader.cursor = self.cursor
            answer = reader.ask()
            assert answer.status_code == 200, (answer.status_code, answer.text)
            page = answer.json()
        self.cursor = page["next_cursor"] or self.cursor
        # nothing is dropped on the way: every item has a record, one page
        assert not page["has_more"], "more than one page"
        assert all("record" in item for item in page["items"]), page["items"]
        items = [
            (item["id"], item["version"], item["record"]) for item in page["items"]
        ]
        if items:
            self.theirs.publish(*items)
        self._read(outcome)

    def again(self, reader: Cast, flow_code: str) -> None:
        """Everything arrives a second time: the reader's "Read again from the
        start", and a read of each page, unchanged."""
        with reader.acting(*ADMIN) as ctx:
            (connection_id,) = local.connections_of(ctx.db, ctx.tenant_id, flow_code)
            found = ctx.db.get(installations(ctx.tenant_id), connection_id)
            config = connections.current_revision(ctx.db, found).config_json
            (flow,) = [
                x
                for x in flows.flows_of(
                    found.connector_key,
                    dict(config or {}),
                    connections.capabilities_of(ctx.db, found),
                )
                if x.code == flow_code
            ]
            copying.read_again(ctx.db, found, flow, actor=str(ctx.actor_id))
        for _ in self.theirs.pages:
            self._read()

    def lost(self) -> None:
        """One read finds the other end gone; what waits there stays."""

        def gone(*_: Any, **__: Any) -> Any:
            raise OSError("made-up: the line is down")

        with pytest.MonkeyPatch.context() as down:
            down.setattr(other_app.socket, "create_connection", gone)
            self.carry("failed")


class _Sides:
    """Both installations, connected, with ERP's stock known in Sub."""

    def __init__(self, sub: Cast, erp: Cast, held: Held, key: str, wires: Any):
        self.sub, self.erp, self.held, self.key = sub, erp, held, key
        self.stock, self.requests, self.answers = wires

    def sub_says(self) -> None:
        self.sub.run_job("inventory", "inventory.store_request_share")
        self.requests.carry()
        self.erp.run_job("inventory", "inventory.store_requests_taken")

    def erp_says(self) -> None:
        self.erp.run_job("inventory", "inventory.store_requests_taken")
        self.answers.carry()
        self.sub.run_job("inventory", "inventory.store_request_follow")


def _erp_store(
    erp: Cast,
    held: Held,
    key: str,
    received: str,
    item: dict[str, str] | None = None,
    store: dict[str, str] | None = None,
) -> None:
    """Books, a store, an item and what came in, all on ERP's own pages."""
    with erp.acting(*_BOSS) as ctx:
        open_books(ctx, held, f"{key}:books")
        accounts = {
            name: open_account(ctx, held, name, group)
            for name, group in (
                ("stock_account", "asset"),
                ("cost_account", "cost"),
                ("intake_account", "owed"),
                ("adjustment_account", "cost"),
                ("difference_account", "cost"),
            )
        }
        make(
            ctx,
            held,
            f"{key}:posting",
            "posting",
            "stock_posting",
            given={"name": "Stock", "books": "true", **accounts},
        )
    with erp.acting(*_STORE) as ctx:
        make(
            ctx,
            held,
            f"{key}:group",
            "group",
            "item_category",
            given={"name": f"Cable {held.run[:6]}"},
        )
        make(
            ctx,
            held,
            f"{key}:item",
            "item",
            "item",
            given={"category_id": held.ids["group"], **(item or {})},
        )
        make(ctx, held, f"{key}:warehouse", "warehouse", "warehouse", given=store)
    _receive(erp, held, f"{key}:receive", received)


def _receive(erp: Cast, held: Held, key: str, quantity: str) -> None:
    _move(
        erp,
        held,
        key,
        key.rsplit(":", 1)[-1],
        {
            "movement": "receipt",
            "to_warehouse": held.ids["warehouse"],
            "from_warehouse": "",
        },
        {"quantity": quantity, "unit_cost": "50.00"},
    )


@contextmanager
def _connected(both: tuple[Cast, Cast], received: str) -> Iterator[_Sides]:
    sub, erp = both
    held, to_stock, to_answers = Held(), Held(), Held()
    key = f"walk:{held.run}"
    _erp_store(erp, held, key, received)
    with (
        keeping(
            erp, held, "store_requests", "store_requests", source=_SUB
        ) as requests_in,
        keeping(sub, to_stock, "stock", "other_stock", source=_ERP) as stock_in,
        keeping(
            sub,
            to_answers,
            "store_request_answers",
            "store_request_answers",
            source=_ERP,
        ) as answers_in,
    ):
        stock_key = connection_key(
            erp,
            to_stock,
            f"{key}:stock-key",
            stock_share.READ_SCOPE,
            application=_SUB,
        )
        answer_key = connection_key(
            erp,
            to_answers,
            f"{key}:answer-key",
            store_request_answer_share.READ_SCOPE,
            application=_SUB,
        )
        request_key = connection_key(
            sub,
            held,
            f"{key}:request-key",
            store_request_share.READ_SCOPE,
            application=_ERP,
        )
        sides = _Sides(
            sub,
            erp,
            held,
            key,
            (
                _Wire(erp, stock_share.RESOURCE, stock_key, stock_in),
                _Wire(sub, store_request_share.RESOURCE, request_key, requests_in),
                _Wire(
                    erp,
                    store_request_answer_share.RESOURCE,
                    answer_key,
                    answers_in,
                ),
            ),
        )
        erp.run_job("inventory", "inventory.stock_share")
        sides.stock.carry()
        sides.answers.carry()  # asking is offered once answers have been read
        yield sides
        _each_holds_its_own(sides)


def _each_holds_its_own(sides: _Sides) -> None:
    """Sub issued nothing and ERP asked nothing."""
    with sides.sub.acting(*_PLANNER) as ctx:
        for model in (MaterialRequest, StockDocument):
            assert not ctx.db.scalars(
                select(model.id).where(model.tenant_id == ctx.tenant_id)
            ).all()
    with sides.erp.acting(*_STORE) as ctx:
        assert not ctx.db.scalars(
            select(StoreRequest.id).where(StoreRequest.tenant_id == ctx.tenant_id)
        ).all()


def _ask(sides: _Sides, quantity: str) -> None:
    """The planner asks for a project of theirs, picking from ERP's list."""
    sub, erp, held, key = sides.sub, sides.erp, sides.held, sides.key
    with erp.acting(*_STORE) as ctx:
        sku = ctx.db.get(Item, UUID(held.ids["item"])).sku
        store = ctx.db.get(Warehouse, UUID(held.ids["warehouse"])).code
    with sub.acting(*_PLANNER) as ctx:
        picked = ctx.db.scalars(
            select(OtherStock.id).where(
                OtherStock.tenant_id == ctx.tenant_id,
                OtherStock.what == OtherStockRow.ITEM,
                OtherStock.sku == sku,
            )
        ).one()
        make(ctx, held, f"{key}:project", "project", "project")
        make(
            ctx,
            held,
            f"{key}:asked",
            "asked",
            "store_request",
            given={
                "asks_for": "material",
                "project_id": held.ids["project"],
                "visit_id": "",
                "ticket_id": "",
                "task_id": "",
                "store": store,
            },
            lines={
                "store_request_line": [
                    {
                        "item_row": str(picked),
                        "words": "",
                        "unit": "",
                        "quantity": quantity,
                    }
                ]
            },
        )
    with sub.acting(*_PLANNER) as ctx:
        act(ctx, held, f"{key}:send", "asked", "store_request", "send")


def _made(sides: _Sides) -> None:
    """ERP's one material request, approved by its store."""
    with sides.erp.acting(*_STORE) as ctx:
        made = ctx.db.scalars(
            select(MaterialRequest).where(MaterialRequest.tenant_id == ctx.tenant_id)
        ).one()
        assert made.status == RequestStatus.SUBMITTED
        sides.held.ids["made"] = str(made.id)
        act(
            ctx,
            sides.held,
            f"{sides.key}:approve",
            "made",
            "material_request",
            "approve",
        )


def _book_the_issue(sides: _Sides, name: str) -> None:
    with sides.erp.acting(*_STORE) as ctx:
        draft = ctx.db.scalars(
            select(StockDocument).where(
                StockDocument.tenant_id == ctx.tenant_id,
                StockDocument.movement == "issue",
                StockDocument.status == "draft",
            )
        ).one()
        sides.held.ids[name] = str(draft.id)
        act(ctx, sides.held, f"{sides.key}:{name}", name, "stock_movement", "book")


def _take_back(sides: _Sides, step: str) -> None:
    with sides.sub.acting(*_PLANNER) as ctx:
        carry_out(
            ctx,
            StoreRequest,
            "ask_withdraw",
            UUID(sides.held.ids["asked"]),
            key=Key("form", f"{sides.key}:{step}"),
            reason="The work is put off",
        )


def _page(sides: _Sides) -> tuple[str, Decimal, Decimal]:
    """What the one who asked reads: the answer, and the line's two amounts."""
    with sides.sub.acting(*_PLANNER) as ctx:
        line_id = ctx.db.scalars(
            select(StoreRequestLine.id).where(
                StoreRequestLine.tenant_id == ctx.tenant_id,
                StoreRequestLine.request == UUID(sides.held.ids["asked"]),
            )
        ).one()
        request = seen(ctx, "store_request", sides.held.ids["asked"])
        line = seen(ctx, "store_request_line", line_id)
        assert request is not None and line is not None
        return (
            request["waiting"],
            Decimal(str(line["issued"])),
            Decimal(str(line["to_come"])),
        )


def _heard(sides: _Sides) -> tuple[Any, Any]:
    with sides.sub.acting(*_PLANNER) as ctx:
        row = ctx.db.get(StoreRequest, UUID(sides.held.ids["asked"]))
        line = ctx.db.scalars(
            select(StoreRequestLine).where(
                StoreRequestLine.tenant_id == ctx.tenant_id,
                StoreRequestLine.request == row.id,
            )
        ).one()
        return (row.status, row.answer_reason), line.issued


@pytest.mark.journey("J77")
@pytest.mark.journey("J56")
@pytest.mark.journey("E69")
def test_asked_in_sub_given_out_in_erp(both: tuple[Cast, Cast]) -> None:
    with _connected(both, "1") as sides:
        _ask(sides, "3")
        # lost once: nothing arrives, and the next read brings it
        sides.sub.run_job("inventory", "inventory.store_request_share")
        sides.requests.lost()
        sides.erp.run_job("inventory", "inventory.store_requests_taken")
        with sides.erp.acting(*_STORE) as ctx:
            assert not ctx.db.scalars(
                select(MaterialRequest.id).where(
                    MaterialRequest.tenant_id == ctx.tenant_id
                )
            ).all()
        sides.sub_says()
        # twice: still one request
        sides.requests.again(sides.erp, "store_requests")
        sides.erp.run_job("inventory", "inventory.store_requests_taken")
        _made(sides)  # one, or ``one()`` fails
        _book_the_issue(sides, "first-issue")  # one of three
        sides.erp_says()
        sides.answers.again(sides.sub, "store_request_answers")
        sides.sub.run_job("inventory", "inventory.store_request_follow")
        state, issued = _heard(sides)
        assert state[0] == StoreRequestStatus.SENT and issued == 1
        assert _page(sides) == ("Partly done", 1, 2)

        _take_back(sides, "back")
        sides.sub_says()
        sides.erp_says()
        state, issued = _heard(sides)
        assert state == (StoreRequestStatus.SENT, "Already issued.") and issued == 1
        assert _page(sides)[0] == "Not withdrawn: it goes on"
        with (
            pytest.raises(ConflictError, match=r"It was asked already, and goes on\."),
        ):
            _take_back(sides, "back-again")

        _receive(sides.erp, sides.held, f"{sides.key}:receive-more", "2")
        sides.erp.run_job("inventory", "inventory.match_requests")
        _book_the_issue(sides, "second-issue")
        sides.erp_says()
        state, issued = _heard(sides)
        assert state[0] == StoreRequestStatus.FINISHED and issued == 3
        assert _page(sides) == ("Done", 3, 0)


@pytest.mark.journey("J77")
@pytest.mark.journey("E69")
def test_asked_back_before_anything_was_given(both: tuple[Cast, Cast]) -> None:
    with _connected(both, "5") as sides:
        _ask(sides, "2")
        sides.sub_says()
        _made(sides)  # its issue is prepared, not booked
        sides.erp_says()
        _take_back(sides, "back")
        sides.sub_says()
        sides.erp_says()
        state, _ = _heard(sides)
        assert state[0] == StoreRequestStatus.WITHDRAWN
        assert _page(sides)[0] == "Withdrawn"
        with sides.erp.acting(*_STORE) as ctx:
            row = ctx.db.get(MaterialRequest, UUID(sides.held.ids["made"]))
            assert row.status == RequestStatus.CANCELLED
        # what was prepared for it doesn't go out
        with refused_saying("The request is not approved."):
            _book_the_issue(sides, "late-issue")


@pytest.mark.journey("J77")
@pytest.mark.journey("E69")
def test_a_store_put_back_to_yesterday_gives_nothing_twice(
    both: tuple[Cast, Cast], yesterday: Cast
) -> None:
    again = Held()
    with _connected(both, "1") as sides:
        _ask(sides, "3")
        sides.sub_says()
        _made(sides)
        _book_the_issue(sides, "first-issue")  # one of three
        sides.erp_says()
        assert _page(sides) == ("Partly done", 1, 2)

        with sides.erp.acting(*_STORE) as ctx:
            item = ctx.db.get(Item, UUID(sides.held.ids["item"]))
            code = ctx.db.get(Warehouse, UUID(sides.held.ids["warehouse"])).code
            same = {"sku": item.sku, "base_uom": item.base_uom}
        _erp_store(yesterday, again, f"{sides.key}:again", "1", same, {"code": code})
        with keeping(
            yesterday, again, "store_requests", "store_requests", source=_SUB
        ) as requests:
            # the list is read again from its beginning, with what was heard
            sides.sub.run_job("inventory", "inventory.store_request_share")
            _Wire(
                sides.sub, store_request_share.RESOURCE, sides.requests.key, requests
            ).carry()
            yesterday.run_job("inventory", "inventory.store_requests_taken")
            yesterday.run_job("inventory", "inventory.match_requests")
    with yesterday.acting(*_STORE) as ctx:
        made = ctx.db.scalars(
            select(MaterialRequest).where(MaterialRequest.tenant_id == ctx.tenant_id)
        ).one()
        assert made.status == RequestStatus.DRAFT
        assert store_request_taken.HELD in (made.explanation or "")
        assert not ctx.db.scalars(
            select(StockDocument.id).where(
                StockDocument.tenant_id == ctx.tenant_id,
                StockDocument.movement == "issue",
            )
        ).all()
        # held and not settled: it says nothing over what was heard
        assert not ctx.db.scalars(
            select(StoreRequestAnswerShare.id).where(
                StoreRequestAnswerShare.tenant_id == ctx.tenant_id
            )
        ).all()
