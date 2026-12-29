"""Payees are taken in from a file's rows, a bad file saves nothing, and the
same records are exported again. The upload page is walked in test_import_page.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel.doctype_resource import import_rows
from dotmac_kernel.testing.kind_conformance import World, _exported

from tests.scenarios.journey import Held, kind
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J83")
@pytest.mark.journey("E81")
def test_rows_go_in_and_come_out(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    item = kind("payee")
    rights = frozenset(
        right
        for right in (
            item.model.__kind__.read,
            item.model.__kind__.change,
            item.model.__kind__.import_right,
            item.model.__kind__.export_right,
        )
        if right
    )
    heading = {name: said for said, name in item.headings.items()}
    rows = [
        {heading["name"]: f"Made-up {number} {held.run[:8]}"}
        for number in ("one", "two")
    ]
    with cast.staff("clerk", rights) as ctx:
        made, refused = import_rows(
            ctx, item, [rows[0], {heading["name"]: ""}], key=f"{key}:bad"
        )
        assert refused and not made, "a row without a name went in"
    with cast.staff("clerk", rights) as ctx:
        made, refused = import_rows(ctx, item, rows, key=f"{key}:good")
        assert len(made) == 2 and not refused, refused
    with cast.staff("clerk", rights) as ctx:
        out = _exported(ctx, item, tuple(made))
        assert len(out) == 2, out
