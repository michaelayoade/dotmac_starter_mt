"""Sub's control figures against the books: a first row, then a day whose total
is booked. Figures that agree report nothing; a receivable the books don't hold,
and a row left out, are reported. Sub is a stand-in. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting import control_figures
from dotmac_accounting.totals_flow import TotalArgs, book_total, queue_total
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.idempotency import fingerprint_of
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.books import open_books
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E11")
def test_control_figures_are_compared_with_the_books(cast: Cast) -> None:
    held = Held()
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"walk:{held.run}:books")
    day = datetime.now(UTC).date().isoformat()
    sender = uuid4()
    document = str(uuid4())
    total = {
        "number": 1,
        "owner": "billing",
        "document": ["daily_total", document],
        "members": ["one"],
        "day": day,
        "currency": "NGN",
        "lines": [
            ["role:receivable", "200.00", "0", [], []],
            ["role:revenue", "0", "200.00", [], [["revenue_class", "services"]]],
        ],
    }

    def arrives(payload: dict) -> SimpleNamespace:
        return SimpleNamespace(
            tenant_id=cast.organisation, installation_id=sender, payload=payload
        )

    with cast.staff("integrator", frozenset()) as ctx:
        queue_total(ctx.db, arrives({"id": document, "record": total}))
    with (
        job_run("accounting:book_daily_total"),
        tenant_session(cast.engine, cast.organisation) as db,
    ):
        book_total(
            db,
            TotalArgs(content=total),
            SimpleNamespace(tenant_id=cast.organisation),
        )

    def row(number: int, totals: list, moved: list, documents: list, owed: str):
        body = {
            "number": number,
            "piece": [1, 1],
            "owner": "billing",
            "day": day,
            "receivable_role": "receivable",
            "tax_roles": [],
            "totals": totals,
            "moved": moved,
            "documents": documents,
            "owed": [["NGN", owed, "0", 0]],
            "tax": [],
            "without_order": [],
        }
        body["checksum"] = fingerprint_of(body)
        return arrives({"record": body})

    moved = [
        ["billing", "NGN", "role:receivable", [], 1, "200.00", "0"],
        [
            "billing",
            "NGN",
            "role:revenue",
            [["revenue_class", "services"]],
            1,
            "0",
            "200.00",
        ],
    ]

    def found() -> dict[str, int]:
        with cast.staff("accounts", frozenset()) as ctx:
            return {
                check.code.removeprefix("ledger.figure_"): len(
                    check.find(ctx.db, ctx.tenant_id)
                )
                for check in control_figures.CHECKS
                if not check.informs
            }

    with cast.staff("integrator", frozenset()) as ctx:
        control_figures.receive(ctx.db, row(1, [], [], [], "0"))
        second = row(2, [total], moved, [["billing", "NGN", 1]], "200.00")
        control_figures.receive(ctx.db, second)
        control_figures.receive(ctx.db, second)
    assert not any(found().values()), found()

    # the sender says more is owed than the books hold, and skips a number
    with cast.staff("integrator", frozenset()) as ctx:
        control_figures.receive(ctx.db, row(4, [], [], [], "250.00"))
    said = found()
    assert said["receivable_differs"] == 1, said
    assert said["row_missing"] == 1, said
