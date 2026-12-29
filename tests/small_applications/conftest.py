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

#: alembic/env.py loads it for every application, in the process that migrates:
#: the kernel's own table for a company's extra fields.
_OF_EVERY_UPGRADE = frozenset(
    {
        "app.features",
        "app.features.custom_fields",
        "app.features.custom_fields.spec",
    }
)


@pytest.fixture(autouse=True)
def nothing_beside_it(request: pytest.FixtureRequest) -> Iterator[None]:
    """What a case loads while it runs. What was loaded before it is asked by
    ``tests/unit/test_small_applications_alone.py``: in a whole run other files
    share the process."""
    package, packages = request.module.APPLICATION, request.module.PACKAGES
    before = set(sys.modules)
    yield
    new = strangers(set(sys.modules) - before, package, packages)
    others = sorted(set(new) - _OF_EVERY_UPGRADE)
    assert not others, f"loaded beside {package}: {others}"
