"""A record's API looks up what the pages look up: the right that reads each
kind of record.

Written new, not run.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel import doctype_resource


def _item() -> object:
    spec = SimpleNamespace(read="zz.own.read", actions=(), version=None, reader=None)
    return SimpleNamespace(
        kind=SimpleNamespace(declared=SimpleNamespace(spec=spec)),
        data=SimpleNamespace(columns=()),
        model=None,
        asks_rights=None,
        lines=(),
    )


def test_the_api_asks_what_reads_each_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: set[str] = set()
    monkeypatch.setattr(doctype_resource, "_secrets", lambda model: ())
    monkeypatch.setattr(
        doctype_resource,
        "_context",
        lambda db, tenant, party, codes: asked.update(codes),
    )
    registry = SimpleNamespace(read_permissions=lambda: {"zz.other": "zz.other.read"})
    state = SimpleNamespace(record_registry=registry)
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    doctype_resource.api_context(
        None,
        None,
        None,
        _item(),
        reads=doctype_resource._record_reads(request),
    )
    assert asked == {"zz.own.read", "zz.other.read"}
