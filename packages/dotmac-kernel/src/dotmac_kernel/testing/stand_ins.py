"""A stand-in that takes only what the real one takes.

A case that replaces a function by ``lambda *a, **k: ...`` also passes when the
product calls it with arguments the function doesn't have. ``stand_in`` keeps
the real signature, as ``create_autospec`` does, and keeps the case's own
body::

    monkeypatch.setattr(
        billing, "charge", stand_in(billing.charge, lambda *a, **k: None)
    )

Give it the real function, read before it is replaced, the way the product
reaches it: ``owner.name``. A method read from its class takes ``self``; one
read from an object doesn't. A ``staticmethod`` put back on its class must be
wrapped in ``staticmethod`` again by the case.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from functools import wraps
from typing import Any

__all__ = ["CalledWrongly", "stand_in"]


class CalledWrongly(BaseException):
    """The real function would not have taken this call.

    Not an ``Exception``: the product's own ``except Exception`` would swallow
    it and the case would pass."""


def stand_in(
    real: Callable[..., Any], answer: Callable[..., Any]
) -> Callable[..., Any]:
    """``answer``, refusing every call ``real`` would refuse."""
    signature = inspect.signature(real)

    @wraps(real)
    def called(*args: Any, **kwargs: Any) -> Any:
        try:
            signature.bind(*args, **kwargs)
        except TypeError as fault:
            name = getattr(real, "__qualname__", repr(real))
            raise CalledWrongly(f"{name}{signature}: {fault}") from None
        return answer(*args, **kwargs)

    return called
