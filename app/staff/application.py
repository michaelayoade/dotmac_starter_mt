"""The staff application: company and staff administration and nothing else.

First start, on the server: migrate with ``app/staff/alembic.ini``, then
``python -m dotmac_staff_workspace.signin.first_administrator`` with
``--assembly app.staff.assembly:assembly``. Jobs run in a second process,
``python -m app.frame.jobs app.staff``.
"""

from __future__ import annotations

from typing import Final

from app.frame.application import Application
from app.frame.blocks import BASE
from app.frame.company import COMPANY

APPLICATION: Final = Application(
    package="app.staff",
    name="dotmac_staff",
    title="Staff",
    blocks=(BASE, COMPANY),
    reads_disabled_features=True,
)

__all__ = ["APPLICATION"]
