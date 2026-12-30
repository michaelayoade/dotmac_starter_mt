"""The error-report address, kept beside the app for processes to read at start.

The kernel reads this file without the database, so reports still leave when the
database is away. The organisation's job keeps it as the connections page says.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.monitoring.settings import MonitoringSettings

from dotmac_integration import live

CAPABILITY: Final = "monitoring.errors.v1"


def _owner(path: Path) -> str:
    try:
        return str(json.loads(path.read_text(encoding="utf-8"))["tenant"])
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def publish(db: Any, tenant_id: UUID) -> None:
    """Write the chosen connection's address, or remove what this organisation
    had written. Takes effect when a process next starts."""
    name = MonitoringSettings.load().errors_address_file
    if not name:
        return
    path = Path(name)
    try:
        client = live.live_client(db, tenant_id, CAPABILITY).client
    except live.NotConnected:
        if _owner(path) == str(tenant_id):
            path.unlink(missing_ok=True)
        return
    text = json.dumps(
        {"tenant": str(tenant_id), "address": client.address, "key": client.key}
    )
    try:
        if path.read_text(encoding="utf-8") == text:
            return
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, draft = tempfile.mkstemp(dir=path.parent)  # readable by its owner only
    with os.fdopen(handle, "w", encoding="utf-8") as written:
        written.write(text)
    os.replace(draft, path)
