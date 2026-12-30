"""For walks that must have nothing beside their own application.

Nothing here, or in what it imports, may name an application or a module: a
conftest is loaded with every file of its folder. ``tests/scenarios`` has the
whole reference application in its own; that is why these stand apart.

A file here says ``APPLICATION`` (its package) and ``PACKAGES``.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator

import pytest

from tests.small_applications.alone import strangers


@pytest.fixture(autouse=True)
def nothing_beside_it(request: pytest.FixtureRequest) -> Iterator[None]:
    """What a case loads while it runs. What was loaded before it is asked by
    ``tests/unit/test_small_applications_alone.py``: in a whole run other files
    share the process."""
    package, packages = request.module.APPLICATION, request.module.PACKAGES
    before = set(sys.modules)
    yield
    others = strangers(set(sys.modules) - before, package, packages)
    assert not others, f"loaded beside {package}: {others}"
