"""Stand in for the sealed store in tests of everything around it.

The engine takes no reader. A test that only needs "these values" or "this
failure" replaces what opens the sealed rows for the length of one call.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Any
from unittest import mock

from dotmac_integration.sealed_store import SealedSecrets


def with_reader(engine_call: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(engine_call)
    def call(*args: Any, resolve_secrets: Any = None, **kwargs: Any) -> Any:
        if resolve_secrets is None:
            return engine_call(*args, **kwargs)
        with mock.patch.object(
            SealedSecrets, "open", lambda self, refs: dict(resolve_secrets(refs))
        ):
            return engine_call(*args, **kwargs)

    return call
