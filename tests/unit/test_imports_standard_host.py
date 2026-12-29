"""An application's own import host replaces the standard one."""

from __future__ import annotations

from typing import Any

from dotmac_imports import host as hosts
from dotmac_imports.host import STANDARD, ImportHost, the_host


class _Storage:
    code = "kept"


def _start(*_: object) -> None:
    return None


def test_the_applications_own_host_is_chosen_over_the_standard(
    monkeypatch: Any,
) -> None:
    own = ImportHost(storage=_Storage(), start=_start)  # type: ignore[arg-type]
    standard = ImportHost(storage=None, start=_start, code=STANDARD)

    monkeypatch.setattr(hosts, "active_contributions", lambda _: (standard, own))

    assert the_host() is own
