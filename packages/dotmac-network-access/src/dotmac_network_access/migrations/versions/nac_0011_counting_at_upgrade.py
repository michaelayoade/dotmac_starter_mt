"""Which connection counts the access servers that already have sessions. It
only adds rows. Of several connections, the one with most open sessions heard in
the day before the server's newest report; then the one heard last; then
by name. A session kept with no connection chooses nothing: the first report
does. The new choice counts nothing dated before the server's newest report:
nobody heard anything later, so nothing later was counted.

Revision ID: nac_0011_counting_at_upgrade
Revises: nac_0010_report_withheld
"""

from __future__ import annotations

from alembic import op

revision = "nac_0011_counting_at_upgrade"
down_revision = "nac_0010_report_withheld"
branch_labels = None
depends_on = None

_CHOOSE = """
INSERT INTO mod_netaccess.counting_connections
  (id, tenant_id, nas_ref, connection_ref, from_at, chosen_by)
SELECT gen_random_uuid(), tenant_id, nas_ref, connection_ref, newest, 'upgrade'
FROM (
  SELECT tenant_id, nas_ref, connection_ref, newest, row_number() OVER (
      PARTITION BY tenant_id, nas_ref
      ORDER BY open_lately DESC, heard DESC, connection_ref
    ) AS place
  FROM (
    SELECT s.tenant_id, s.nas_ref, s.connection_ref, n.newest,
      count(*) FILTER (
        WHERE s.state = 'active'
          AND s.last_seen_at >= n.newest - interval '1 day'
      ) AS open_lately,
      max(least(s.last_seen_at, now())) AS heard
    FROM mod_netaccess.sessions s
    JOIN (
      SELECT tenant_id, nas_ref, max(least(last_seen_at, now())) AS newest
      FROM mod_netaccess.sessions
      GROUP BY tenant_id, nas_ref
    ) n ON n.tenant_id = s.tenant_id AND n.nas_ref = s.nas_ref
    WHERE coalesce(s.connection_ref, '') <> ''
    GROUP BY s.tenant_id, s.nas_ref, s.connection_ref, n.newest
  ) heard_by
) ranked
WHERE place = 1 AND NOT EXISTS (
  SELECT 1 FROM mod_netaccess.counting_connections c
  WHERE c.tenant_id = ranked.tenant_id AND c.nas_ref = ranked.nas_ref
)
"""

_TABLES = ("sessions", "counting_connections")


def upgrade() -> None:
    # every organisation's rows are read and written: the owner, for this step
    for table in _TABLES:
        op.execute(f"ALTER TABLE mod_netaccess.{table} NO FORCE ROW LEVEL SECURITY")
    op.execute(_CHOOSE)
    for table in _TABLES:
        op.execute(f"ALTER TABLE mod_netaccess.{table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    for table in _TABLES:
        op.execute(f"ALTER TABLE mod_netaccess.{table} NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "DELETE FROM mod_netaccess.counting_connections WHERE chosen_by = 'upgrade'"
    )
    for table in _TABLES:
        op.execute(f"ALTER TABLE mod_netaccess.{table} FORCE ROW LEVEL SECURITY")
