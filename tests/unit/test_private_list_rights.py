"""The general lists (files, messages) ask a private record's own rule about
their rows, so they look up what that rule asks: discipline cases' own."""

from types import SimpleNamespace
from typing import Any

from dotmac_people import manifest  # noqa: F401  (declares the records)
from dotmac_staff_workspace.list_runtime import permission_codes


def test_who_sees_every_discipline_case_is_looked_up() -> None:
    spec: Any = SimpleNamespace(
        read="shop.read",
        code="shop.files",
        filters=(),
        export_permission=None,
        actions=(),
        version=None,
        reader=None,
    )
    assert "people.discipline_case.read_unopened_own" in permission_codes(spec)
