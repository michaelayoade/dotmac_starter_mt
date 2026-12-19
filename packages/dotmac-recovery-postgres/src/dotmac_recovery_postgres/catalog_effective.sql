-- What each role in the closure can ACTUALLY do. The half a dump does not
-- carry and the half an isolation claim has to rest on.
--
-- PROVENANCE: ported from Vendor CP's `capture_catalog.sql` (dotmac_cp
-- 754be1fb) `eff_tables` / `eff_schemas`, with two changes: the role set is a
-- parameter (a placeholder the caller replaces with a text[] literal),
-- and the four per-column privileges are read as
-- `has_table_privilege OR has_any_column_privilege`, as
-- `EffectivePrivilegeFact` documents. `has_table_privilege` alone misses a
-- privilege that arrives through a column-level grant.
--
-- Superusers are skipped: they hold everything and are never carried.

WITH rs AS (
  SELECT r.oid, r.rolname FROM pg_roles r
  WHERE r.rolname = ANY(@@ROLE_ARRAY@@) AND NOT r.rolsuper
),
eff_tables AS (
  SELECT COALESCE(jsonb_agg(jsonb_build_object(
    'role', rs.rolname, 'scope','table',
    'identity', n.nspname||'.'||c.relname,
    'privilege', p.priv,
    'holds', CASE WHEN p.priv IN ('SELECT','INSERT','UPDATE','REFERENCES')
                  THEN has_table_privilege(rs.oid, c.oid, p.priv)
                       OR has_any_column_privilege(rs.oid, c.oid, p.priv)
                  ELSE has_table_privilege(rs.oid, c.oid, p.priv) END
  ) ORDER BY rs.rolname, n.nspname, c.relname, p.priv), '[]'::jsonb) AS v
  FROM rs
  CROSS JOIN LATERAL (VALUES ('SELECT'),('INSERT'),('UPDATE'),('DELETE'),
                             ('TRUNCATE'),('REFERENCES'),('TRIGGER')) AS p(priv)
  CROSS JOIN pg_class c
  JOIN pg_namespace n ON n.oid=c.relnamespace
  WHERE c.relkind IN ('r','p','v','m','f')
    AND n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema'
    AND c.oid NOT IN (SELECT objid FROM pg_depend
                   WHERE deptype = 'e' AND classid = 'pg_class'::regclass)
),
eff_schemas AS (
  SELECT COALESCE(jsonb_agg(jsonb_build_object(
    'role', rs.rolname, 'scope','schema', 'identity', n.nspname,
    'privilege', p.priv,
    'holds', has_schema_privilege(rs.oid, n.oid, p.priv)
  ) ORDER BY rs.rolname, n.nspname, p.priv), '[]'::jsonb) AS v
  FROM rs
  CROSS JOIN LATERAL (VALUES ('USAGE'),('CREATE')) AS p(priv)
  CROSS JOIN pg_namespace n
  WHERE n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema'
)
SELECT jsonb_build_object(
  'effective_tables', (SELECT v FROM eff_tables),
  'effective_schemas', (SELECT v FROM eff_schemas)
)::text;
