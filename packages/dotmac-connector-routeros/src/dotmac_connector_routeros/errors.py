"""Closed failure codes. A router's own words never leave the connector."""

from __future__ import annotations


class RouterError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class NotSent(RouterError):
    """Nothing that could change the router reached it."""


class Lost(RouterError):
    """Sent, and the answer did not come back whole. Read before anything else."""


class Rejected(RouterError):
    """The router answered and said no."""


__all__ = ["Lost", "NotSent", "Rejected", "RouterError"]
