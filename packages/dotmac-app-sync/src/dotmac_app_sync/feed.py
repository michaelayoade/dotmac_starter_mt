"""Where an application publishes its change list, and the headers it sends.

The body of a page is what the kernel writes
(``dotmac_kernel.resource_api.ChangesPage.as_dict``). It does not say who wrote
it, so the publishing route adds three response headers. The route is
``GET feed_path(resource)`` with the ``after`` and ``limit`` query parameters and
the read key in ``KEY_HEADER``. The reader is ``dotmac_integration.app_feed``.
"""

from __future__ import annotations

import re
from typing import Final

from dotmac_app_sync.contracts import EnvelopeInvalid

#: The longest cursor a reader takes.
MAX_CURSOR_LENGTH: Final = 512
#: The kernel's machine-key header.
KEY_HEADER: Final = "X-Api-Key"

SOURCE_HEADER: Final = "X-Dotmac-Application"
RESOURCE_HEADER: Final = "X-Dotmac-Resource"
FORMAT_HEADER: Final = "X-Dotmac-Feed-Format"
FEED_FORMAT: Final = "1"

_RESOURCE = re.compile(r"[A-Za-z0-9_-]{1,100}")


def feed_path(resource: str) -> str:
    if not isinstance(resource, str) or _RESOURCE.fullmatch(resource) is None:
        raise EnvelopeInvalid("invalid_value")
    return f"/api/v1/{resource}/changes"


__all__ = [
    "FEED_FORMAT",
    "FORMAT_HEADER",
    "KEY_HEADER",
    "MAX_CURSOR_LENGTH",
    "RESOURCE_HEADER",
    "SOURCE_HEADER",
    "feed_path",
]
