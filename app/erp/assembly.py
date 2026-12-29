"""The ERP's assembly: the blocks of ``app.erp.blocks``, composed.

First start, on the server: the deploy engine makes the database, its logins and
the keys, runs the upgrade (``alembic -c app/erp/alembic.ini upgrade heads``)
and starts the three programs of ``deploy/erp.toml``; then once
``dotmac-deploy app first-admin`` with ``--assembly app.erp.assembly:assembly``.
"""

from __future__ import annotations

from app.erp.blocks import BLOCKS
from app.erp.composition import erp_of, modules_of
from app.erp.migrations import require_written

assembly = erp_of(BLOCKS, migration_config=require_written(modules_of(BLOCKS)))

__all__ = ["assembly"]
