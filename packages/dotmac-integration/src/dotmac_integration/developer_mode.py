"""Whether this process has been told it is a developer's.

The engine asks and tells a connector under
:data:`~dotmac_integration.spi.DEVELOPER_CONFIG_KEY`: a connector does not read
the app's settings.
"""

from __future__ import annotations

from dotmac_kernel.api_documentation import DEVELOPMENT, classify_environment
from dotmac_kernel.config import settings


def developer_mode() -> bool:
    """Nothing stated is not."""
    return classify_environment(settings.environment or None) == DEVELOPMENT
