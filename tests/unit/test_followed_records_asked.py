"""D-1798: a dimension may follow every record list with a code and a name, and
the question for its records is one the reader takes. Built, never sent."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from dotmac_accounting import dimensions
from dotmac_kernel import dataset_query
from dotmac_kernel.config import settings
from sqlalchemy.dialects import postgresql

from app.example.assembly import assembly


class _Built(Exception):
    pass


class _Unsent:
    """A session that compiles the question and stops there."""

    def execute(self, statement: Any) -> Any:
        statement.compile(dialect=postgresql.dialect())
        raise _Built


def test_every_followable_list_is_asked_on_a_road(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "session_hash_secret", "unit-test-" * 4)
    monkeypatch.setattr(dataset_query, "_served", dataset_query._served or uuid4())
    followable = [
        data
        for module in assembly.modules
        for data in module.datasets
        if {"code", "name"} <= {column.name for column in data.columns}
        and data.key is not None
    ]
    assert followable
    for data in followable:
        with pytest.raises(_Built):
            dimensions._records(_Unsent(), dataset_query._served, data)  # type: ignore[arg-type]
