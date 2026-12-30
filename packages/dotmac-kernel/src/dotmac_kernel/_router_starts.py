"""The start and stop work of an app's routers, one after another.

FastAPI's ``include_router`` puts a new lifespan around the one before, whether
the router has start work or not. An app of a few hundred routers then starts
that many calls deep and stops with ``RecursionError``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from fastapi import FastAPI

_MERGED = {"original_context", "nested_context"}


def starts_of(context: Callable[[Any], Any]) -> list[Callable[[Any], Any]]:
    """What FastAPI put around each other, in the order it starts them. A
    lifespan it did not make is one start, whatever that does inside."""
    waiting, found = [context], []
    while waiting:
        one = waiting.pop()
        made = getattr(one, "__wrapped__", None)
        code = getattr(made, "__code__", None)
        if (
            getattr(made, "__module__", None) == "fastapi.routing"
            and code is not None
            and set(code.co_freevars) == _MERGED
        ):
            cells = (cell.cell_contents for cell in getattr(made, "__closure__", ()))
            held = dict(zip(code.co_freevars, cells, strict=True))
            waiting += [held["nested_context"], held["original_context"]]
        else:
            found.append(one)
    return found


def start_side_by_side(app: FastAPI) -> None:
    """Every start runs as before, in the same order, and stops in the reverse
    one; none runs inside another's call."""
    starts = starts_of(app.router.lifespan_context)
    if len(starts) == 1:
        return

    @asynccontextmanager
    async def lifespan(started: Any) -> AsyncIterator[dict[str, Any] | None]:
        state: dict[str, Any] | None = None
        async with AsyncExitStack() as stack:
            for start in starts:
                given = await stack.enter_async_context(start(started))
                if given is not None:
                    # the app's own answer stands over a router's, as before
                    state = {**given, **(state or {})}
            yield state

    app.router.lifespan_context = lifespan
