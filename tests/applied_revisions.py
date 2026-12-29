"""What a migrated database has applied, not only what it records.

``alembic_version`` holds heads. A head that another revision depends on is
applied but has no row of its own, so it is found by walking the graph down
from the rows.
"""

from __future__ import annotations

import sqlalchemy as sa


def recorded_and_applied(connection, scripts) -> tuple[frozenset, frozenset]:
    """The recorded rows, and every revision they reach in this script graph."""
    recorded = frozenset(
        connection.scalars(sa.text("SELECT version_num FROM public.alembic_version"))
    )
    assert recorded, "no revision is recorded"
    applied = frozenset(
        script.revision for script in scripts.iterate_revisions(tuple(recorded), "base")
    )
    return recorded, applied
