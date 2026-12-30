"""The real file maker makes nothing from data where each record carries a
right of its own: who may open the file could not be said. Not run.

Real: the maker and the data (customers at risk). Stood in: who the person is
and the finding of a published layout, which need a database."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from dotmac_customers import manifest as _customers  # noqa: F401  (declares it)
from dotmac_kernel import doctype_resource
from dotmac_reporting import duty_files, layouts

_DAY = date(2026, 3, 2)


def test_data_with_a_right_per_record_makes_no_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = doctype_resource._RESOURCES["customers.risk"].data
    assert data.reader.row_right is not None
    layout = SimpleNamespace(code="a", data=data.code, version=1, name="A")
    viewer = SimpleNamespace(holds=lambda right: True, person_id=uuid.uuid4())
    monkeypatch.setattr(duty_files, "_viewer", lambda *a: viewer)
    monkeypatch.setattr(duty_files, "find_dataset", lambda code, who: data)
    monkeypatch.setattr(layouts, "offered", lambda db, **k: [layout])
    monkeypatch.setattr(
        layouts, "make_file", lambda *a, **k: pytest.fail("a file was made")
    )

    made = duty_files._Maker().make(
        None,
        uuid.uuid4(),
        viewer.person_id,
        f"a {data.code}",
        _DAY,
        _DAY,
        datetime.now(UTC),
    )

    assert made.content == b"" and made.rights == ()
    assert made.unknown == data.label
