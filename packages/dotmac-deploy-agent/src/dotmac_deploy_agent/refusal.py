"""A refusal is a short code. Text from tools or the control plane never travels."""

from __future__ import annotations


class Refusal(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code
