"""A walk names each step before it takes it, so that one that ends says where."""

from __future__ import annotations

import httpx

#: How such a line begins.
STEP = "walk: "


def say(step: str) -> None:
    print(f"{STEP}{step}", flush=True)


def say_request(request: httpx.Request) -> None:
    """The address alone: what is asked or sent may hold a link or a password."""
    say(f"{request.method} {request.url.path}")
