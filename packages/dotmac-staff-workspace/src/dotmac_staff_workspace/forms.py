"""Reading a posted form, shared by the sign-in and access screens."""

from __future__ import annotations

from fastapi import Request
from starlette.datastructures import FormData


async def read_form(request: Request) -> FormData:
    """Read the form in a dependency so the handler itself can be a plain `def`
    (run in a worker thread) and never block the event loop on database work."""
    return await request.form()


__all__ = ["read_form"]
