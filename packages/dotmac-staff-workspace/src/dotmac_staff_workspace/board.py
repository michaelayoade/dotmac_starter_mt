"""A list with a status, seen as columns: the same rows, filters and rights.

A card offers the actions that move it, each on the action's own page with its
questions and preview. No action, no move."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from dotmac_kernel.doctype_resource import resource_of

from dotmac_staff_workspace.list_routes import Opened
from dotmac_staff_workspace.record_parts import row_actions


def moving(code: str) -> bool:
    """Whether the list has a board: its records are moved by actions."""
    item = resource_of(code)
    return item is not None and any(s.to for s in item.model.__kind__.lifecycle.actions)


def board(opened: Opened, rows: Sequence[Any], page_path: str) -> list[dict[str, Any]]:
    """The statuses in the order a record goes through them, each with the cards
    of ``rows`` (the rows of this page of the list) that are in it."""
    item = resource_of(opened.spec.code)
    assert item is not None
    life = item.model.__kind__.lifecycle
    states = [life.start]
    states += [s.to for s in life.actions if s.to]
    states += [name for s in life.actions for name in s.from_states]
    states += life.running
    columns: dict[str, list[dict[str, Any]]] = {
        state: [] for state in states if state != "*"
    }
    # a row holds the status, or the word it is shown as
    words = {name.replace("_", " ").capitalize(): name for name in columns}
    moves = row_actions(
        opened,
        opened.ctx,
        item,
        [row.record for row in rows],
        page_path,
        only=[s.code for s in life.actions if s.to],
    )
    for number, row in enumerate(rows):
        held = row.record.get(life.column)
        held = str(getattr(held, "value", held))
        named = next((c for c in row.cells if c.href), row.cells[0])
        columns.setdefault(words.get(held, held), []).append(
            {
                "title": named.text,
                "href": named.href,
                "moves": moves[number] if moves else [],
            }
        )
    return [
        {"title": state.replace("_", " ").capitalize(), "cards": cards}
        for state, cards in columns.items()
    ]
