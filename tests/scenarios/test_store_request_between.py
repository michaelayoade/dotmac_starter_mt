"""A request to another application's store, there and back. Each side is walked
with the other as a list served on this computer: asking (J77, J56), and being
asked for something to buy and for material (E69, J56), with a withdrawal.
Written new, not run.

Stand-ins: the other application's list and its reading of ours; the made-up
secrets; the jobs are started by the walk.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from dotmac_inventory import store_request_answer_share, store_request_share
from dotmac_inventory.models import (
    Item,
    MaterialRequest,
    RequestStatus,
    StoreRequest,
    StoreRequestLine,
    StoreRequestStatus,
    Warehouse,
)
from dotmac_kernel.commands import Key
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.testing.kind_conformance import World
from dotmac_procurement.contracts import RequisitionStatus
from dotmac_procurement.models import PurchaseRequisition
from sqlalchemy import select

from tests.scenarios import roles
from tests.scenarios.journey import Held, act, make
from tests.scenarios.other_app import (
    connection_key,
    hashing_keys,
    keeping,
    reading,
    sealing,
)
from tests.scenarios.people import Cast, seen

_THEM = "made_up_sub"
_PLANNER = ("planner", "planner")
_STORE = ("storekeeper", "stores")
_BUYER = roles.BUYER | {"procurement.purchase_request.cancel"}


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    with sealing(made), hashing_keys():
        yield made
    made.close()


def _their_key(cast: Cast, held: Held, key: str, right: str) -> str:
    """A key named for the other application, on the keys page. A connection that
    reads from it comes first, or the page doesn't offer the name."""
    return connection_key(cast, held, key, right, application=_THEM)


def _one(ctx: Any, model: Any) -> Any:
    return ctx.db.scalars(select(model).where(model.tenant_id == ctx.tenant_id)).one()


@pytest.mark.journey("J77")
@pytest.mark.journey("J56")
def test_something_to_buy_is_asked_of_their_store(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with keeping(cast, held, "store_request_answers", "store_request_answers") as (
        theirs,
        read,
    ):
        read()  # asking is offered once their answers have been read
        with cast.acting(*_PLANNER) as ctx:
            make(ctx, held, f"{key}:project", "project", "project")
            make(
                ctx,
                held,
                f"{key}:request",
                "request",
                "store_request",
                given={
                    "asks_for": "buy",
                    "project_id": held.ids["project"],
                    "visit_id": "",
                    "ticket_id": "",
                    "task_id": "",
                    "store": "",
                },
                lines={
                    "store_request_line": [
                        {
                            "item_row": "",
                            "words": "Concrete pole",
                            "unit": "each",
                            "quantity": "2",
                        }
                    ]
                },
            )
        for step in ("submit", "approve"):
            with cast.acting(*_PLANNER) as ctx:
                act(ctx, held, f"{key}:{step}", "request", "store_request", step)
        cast.run_job("inventory", "inventory.store_request_share")
        share_key = _their_key(cast, held, f"{key}:key", store_request_share.READ_SCOPE)
        with reading(cast, store_request_share.RESOURCE, share_key) as other:
            (sent,) = other.changes()
        assert sent["asks_for"] == "buy" and sent["store_code"] is None
        (line,) = sent["lines"]
        assert line["words"] == "Concrete pole" and line["quantity"] == "2"

        record_id = UUID(held.ids["request"])
        theirs.publish(
            (
                "a-1",
                1,
                {
                    "request": str(record_id),
                    "number": "PR-9",
                    "state": "done",
                    "reason": None,
                    "expected_on": None,
                    "lines": [
                        {
                            "id": line["id"],
                            "asked": "2",
                            "issued": "2",
                            "to_come": "0",
                            "serials": [],
                        }
                    ],
                },
            )
        )
        read()
        cast.run_job("inventory", "inventory.store_request_follow")
    with cast.acting(*_PLANNER) as ctx:
        row = ctx.db.get(StoreRequest, record_id)
        assert row.status == StoreRequestStatus.FINISHED
        assert row.answer_number == "PR-9"
        line = _one(ctx, StoreRequestLine)
        assert line.issued == 2
        page = seen(ctx, "store_request", record_id)
        assert page is not None and page["waiting"] == "Done"
        shown = seen(ctx, "store_request_line", line.id)
        assert shown is not None and str(shown["issued"]).startswith("2")


def _asked(sort: str, line: dict[str, Any], **more: Any) -> dict[str, Any]:
    """What their list says of one request."""
    return {
        "number": "SR-0001",
        "asks_for": sort,
        "job_kind": "visit",
        "job_id": "their-visit",
        "job_number": "V-1",
        "project": None,
        "store_code": None,
        "needed_by": None,
        "priority": "normal",
        "what_for": "A repair",
        "asker": None,
        "lines": [{"id": "l-1", "note": None, "issued": None, **line}],
        "answered": None,
        "withdraw": None,
        **more,
    }


def _answers(cast: Cast, held: Held, key: str) -> str:
    return _their_key(cast, held, key, store_request_answer_share.READ_SCOPE)


def _answer_of(cast: Cast, read_key: str) -> dict[str, Any]:
    with reading(cast, store_request_answer_share.RESOURCE, read_key) as other:
        return other.changes()[-1]


@pytest.mark.journey("E69")
def test_their_request_to_buy_is_a_draft_the_buyers_decide(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    words = {"code": None, "words": "Concrete pole", "unit": "each", "quantity": "2"}
    with keeping(cast, held, "store_requests", "store_requests") as (theirs, read):
        theirs.publish(("r-1", 1, _asked("buy", words)))
        read()
        cast.run_job("inventory", "inventory.store_requests_taken")
        read_key = _answers(cast, held, f"{key}:key")
        first = _answer_of(cast, read_key)
        assert first["request"] == "r-1" and first["state"] == "taken"

        theirs.publish(("r-1", 2, _asked("buy", words, withdraw="Not needed")))
        read()
        cast.run_job("inventory", "inventory.store_requests_taken")
        with cast.staff("buyer", _BUYER) as ctx:
            draft = _one(ctx, PurchaseRequisition)
            assert draft.status == RequisitionStatus.DRAFT
            # beside it, never in the text an approver signs
            assert "They ask to withdraw this" in (draft.other_says or "")
            assert "They ask to withdraw this" not in (draft.justification or "")
            page = seen(ctx, "purchase_request", draft.id)
            assert page is not None and "withdraw this" in page["other_says"]
            carry_out(
                ctx,
                PurchaseRequisition,
                "cancel",
                draft.id,
                key=Key("form", f"{key}:cancel"),
                reason="Not needed any more",
            )
        cast.run_job("inventory", "inventory.store_requests_taken")
        assert _answer_of(cast, read_key)["state"] == "withdrawn"


@pytest.mark.journey("E69")
@pytest.mark.journey("J56")
def test_their_material_request_is_approved_here_and_asked_back(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.acting(*_STORE) as ctx:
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
            given={"category_id": held.ids["group"]},
        )
        make(ctx, held, f"{key}:warehouse", "warehouse", "warehouse")
        item = ctx.db.get(Item, UUID(held.ids["item"]))
        line = {
            "code": item.sku,
            "words": None,
            "unit": item.base_uom,
            "quantity": "3",
        }
        store = ctx.db.get(Warehouse, UUID(held.ids["warehouse"])).code
    asked = _asked("material", line, store_code=store)
    with keeping(cast, held, "store_requests", "store_requests") as (theirs, read):
        theirs.publish(("r-2", 1, asked))
        read()
        cast.run_job("inventory", "inventory.store_requests_taken")
        with cast.acting(*_STORE) as ctx:
            made = _one(ctx, MaterialRequest)
            assert made.status == RequestStatus.SUBMITTED
            held.ids["request"] = str(made.id)
            act(ctx, held, f"{key}:approve", "request", "material_request", "approve")
        cast.run_job("inventory", "inventory.store_requests_taken")
        read_key = _answers(cast, held, f"{key}:key")
        assert _answer_of(cast, read_key)["state"] == "approved"

        theirs.publish(("r-2", 2, {**asked, "withdraw": "The visit is off"}))
        read()
        # once to cancel and say so, in one run
        cast.run_job("inventory", "inventory.store_requests_taken")
        assert _answer_of(cast, read_key)["state"] == "withdrawn"
    with cast.acting(*_STORE) as ctx:
        assert _one(ctx, MaterialRequest).status == RequestStatus.CANCELLED
