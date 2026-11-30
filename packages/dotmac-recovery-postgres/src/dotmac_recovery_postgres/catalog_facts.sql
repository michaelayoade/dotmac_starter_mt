-- Read one database's catalogue into the facts a recovery bundle is checked
-- against. Emits ONE jsonb document as a single line.
--
-- PROVENANCE: ported from Vendor CP's `capture_catalog.sql` (dotmac_cp
-- 754be1fb, src/vendor_cp/recovery/capture_catalog.sql), generalised. Changes:
--   * jsonb output (a single line, so a stdin-driven psql session can frame it);
--   * the migration version tables are a typed parameter, not a literal;
--   * extension-owned objects are excluded (a restore recreates them owned by
--     the restoring superuser, so their owner is not source evidence);
--   * views, materialised views, routines' EXECUTE grants and column ACLs are
--     read, as COMPONENTS requires;
--   * EFFECTIVE privileges moved to `catalog_effective.sql`, which takes the
--     role closure as a parameter: the closure is derived from what THIS file
--     reports, and computing every role's effective matrix on a shared cluster
--     would read other products' roles for nothing.
--
-- Rules this file holds:
--   * NOTHING here reads a password, a verifier or row data. `rolpassword` is
--     never selected. The catalogue proves a database's SHAPE and its
--     authorisation; credentials are re-supplied after a restore.
--   * PUBLIC is a pseudo-role spelled `PUBLIC` everywhere. Grantee OID 0 means
--     PUBLIC and `pg_get_userbyid(0)` returns 'unknown (OID=0)'.
--   * the membership-options placeholder is replaced by the caller: PostgreSQL 16 keeps
--     INHERIT and SET per MEMBERSHIP, earlier majors derive them from the
--     member's own `rolinherit`.
--   * the version-heads placeholder is replaced by the caller with a UNION ALL over the
--     configured migration version tables.

WITH
excluded_ext AS (
  SELECT classid, objid FROM pg_depend WHERE deptype = 'e'
),
roles AS (
  SELECT COALESCE(jsonb_agg(jsonb_build_object(
    'name', r.rolname,
    'can_login', r.rolcanlogin,
    'inherit', r.rolinherit,
    'superuser', r.rolsuper,
    'createrole', r.rolcreaterole,
    'createdb', r.rolcreatedb,
    'replication', r.rolreplication,
    'bypassrls', r.rolbypassrls,
    'connection_limit', r.rolconnlimit
  ) ORDER BY r.rolname), '[]'::jsonb) AS v
  FROM pg_roles r
  WHERE r.rolname NOT LIKE 'pg\_%'
),
memberships AS (
  SELECT COALESCE(jsonb_agg(jsonb_build_object(
    'member', m.rolname,
    'role', g.rolname,
    'admin_option', a.admin_option,
    @@MEMBERSHIP_OPTIONS@@
  ) ORDER BY m.rolname, g.rolname), '[]'::jsonb) AS v
  FROM pg_auth_members a
  JOIN pg_roles m ON m.oid = a.member
  JOIN pg_roles g ON g.oid = a.roleid
  WHERE m.rolname NOT LIKE 'pg\_%'
),
ownership AS (
  SELECT COALESCE(jsonb_agg(x ORDER BY x->>'kind', x->>'identity'), '[]'::jsonb) AS v FROM (
    SELECT jsonb_build_object('kind','schema','identity',n.nspname,
                              'owner',pg_get_userbyid(n.nspowner)) AS x
      FROM pg_namespace n
     WHERE n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema'
    UNION ALL
    SELECT jsonb_build_object(
             'kind', CASE c.relkind WHEN 'S' THEN 'sequence'
                                    WHEN 'v' THEN 'view'
                                    WHEN 'm' THEN 'view'
                                    WHEN 'f' THEN 'table'
                                    ELSE 'table' END,
             'identity', n.nspname||'.'||c.relname,
             'owner', pg_get_userbyid(c.relowner))
      FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
     WHERE c.relkind IN ('r','p','S','v','m','f')
       AND n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema'
       AND c.oid NOT IN (SELECT objid FROM excluded_ext WHERE classid = 'pg_class'::regclass)
    UNION ALL
    SELECT jsonb_build_object('kind','type','identity',n.nspname||'.'||t.typname,
                              'owner',pg_get_userbyid(t.typowner))
      FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace
     WHERE n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema'
       AND (t.typtype IN ('e','d')
            OR (t.typtype = 'c' AND EXISTS (
                  SELECT 1 FROM pg_class tc
                   WHERE tc.oid = t.typrelid AND tc.relkind = 'c')))
       AND t.oid NOT IN (SELECT objid FROM excluded_ext WHERE classid = 'pg_type'::regclass)
    UNION ALL
    SELECT jsonb_build_object('kind','routine',
             'identity', n.nspname||'.'||p.proname||'('||
                         pg_get_function_identity_arguments(p.oid)||')',
             'owner', pg_get_userbyid(p.proowner))
      FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
     WHERE n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema'
       AND p.oid NOT IN (SELECT objid FROM excluded_ext WHERE classid = 'pg_proc'::regclass)
  ) s
),
-- Direct grants, expanded from the ACL arrays: the half a dump carries.
-- A NULL ACL means "the default" and an explicit ACL equal to the default is
-- the same fact, which pg_dump does not re-emit; both are read through
-- `acldefault` so a faithful restore never reports a phantom lost grant.
privileges AS (
  SELECT COALESCE(jsonb_agg(x ORDER BY x->>'scope', x->>'identity',
                            x->>'grantee', x->>'privilege'), '[]'::jsonb) AS v
  FROM (
    SELECT jsonb_build_object(
      'scope', CASE c.relkind WHEN 'S' THEN 'sequence' ELSE 'table' END,
      'identity', n.nspname||'.'||c.relname,
      'grantee', CASE WHEN acl.grantee = 0 THEN 'PUBLIC'
                      ELSE pg_get_userbyid(acl.grantee) END,
      'privilege', acl.privilege_type,
      'grantor', pg_get_userbyid(acl.grantor),
      'grantable', acl.is_grantable) AS x
      FROM pg_class c
      JOIN pg_namespace n ON n.oid=c.relnamespace,
           aclexplode(COALESCE(c.relacl, acldefault(
             CASE c.relkind WHEN 'S' THEN 's'::"char" ELSE 'r'::"char" END,
             c.relowner))) AS acl
     WHERE c.relkind IN ('r','p','S','v','m','f')
       AND n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema'
       AND c.oid NOT IN (SELECT objid FROM excluded_ext WHERE classid = 'pg_class'::regclass)
    UNION ALL
    SELECT jsonb_build_object(
      'scope','schema','identity',n.nspname,
      'grantee', CASE WHEN acl.grantee = 0 THEN 'PUBLIC'
                      ELSE pg_get_userbyid(acl.grantee) END,
      'privilege', acl.privilege_type,
      'grantor', pg_get_userbyid(acl.grantor),
      'grantable', acl.is_grantable)
      FROM pg_namespace n,
           aclexplode(COALESCE(n.nspacl, acldefault('n', n.nspowner))) AS acl
     WHERE n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema'
    UNION ALL
    SELECT jsonb_build_object(
      'scope','function',
      'identity', n.nspname||'.'||p.proname||'('||
                  pg_get_function_identity_arguments(p.oid)||')',
      'grantee', CASE WHEN acl.grantee = 0 THEN 'PUBLIC'
                      ELSE pg_get_userbyid(acl.grantee) END,
      'privilege', acl.privilege_type,
      'grantor', pg_get_userbyid(acl.grantor),
      'grantable', acl.is_grantable)
      FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace,
           aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) AS acl
     WHERE n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema'
       AND p.oid NOT IN (SELECT objid FROM excluded_ext WHERE classid = 'pg_proc'::regclass)
    UNION ALL
    -- Column-level ACLs are a first-class scope: a column revocation under a
    -- table-level grant is a NARROWING a table-only comparison cannot see.
    SELECT jsonb_build_object(
      'scope','column',
      'identity', n.nspname||'.'||c.relname||'.'||a.attname,
      'grantee', CASE WHEN acl.grantee = 0 THEN 'PUBLIC'
                      ELSE pg_get_userbyid(acl.grantee) END,
      'privilege', acl.privilege_type,
      'grantor', pg_get_userbyid(acl.grantor),
      'grantable', acl.is_grantable)
      FROM pg_attribute a
      JOIN pg_class c ON c.oid = a.attrelid
      JOIN pg_namespace n ON n.oid = c.relnamespace,
           aclexplode(a.attacl) AS acl
     WHERE a.attacl IS NOT NULL AND NOT a.attisdropped AND a.attnum > 0
       AND c.relkind IN ('r','p','v','m','f')
       AND n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema'
       AND c.oid NOT IN (SELECT objid FROM excluded_ext WHERE classid = 'pg_class'::regclass)
  ) s
),
functions AS (
  SELECT COALESCE(jsonb_agg(jsonb_build_object(
    'signature', n.nspname||'.'||p.proname||'('||
                 pg_get_function_identity_arguments(p.oid)||')',
    'owner', pg_get_userbyid(p.proowner),
    'security_definer', p.prosecdef,
    'public_may_execute', has_function_privilege('public', p.oid, 'EXECUTE'),
    'executors', COALESCE((
      SELECT jsonb_agg(DISTINCT CASE WHEN a.grantee = 0 THEN 'PUBLIC'
                      ELSE pg_get_userbyid(a.grantee) END)
        FROM aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) a
       WHERE a.privilege_type='EXECUTE'
    ), '[]'::jsonb)
  ) ORDER BY n.nspname, p.proname,
             pg_get_function_identity_arguments(p.oid)), '[]'::jsonb) AS v
  FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
  WHERE n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema'
    AND p.oid NOT IN (SELECT objid FROM excluded_ext WHERE classid = 'pg_proc'::regclass)
),
default_privileges AS (
  SELECT COALESCE(jsonb_agg(x ORDER BY x->>'owner', x->>'schema',
                            x->>'object_kind', x->>'grantee', x->>'privilege'),
                  '[]'::jsonb) AS v
  FROM (
    SELECT jsonb_build_object(
      'owner', pg_get_userbyid(d.defaclrole),
      'schema', COALESCE(n.nspname,''),
      'object_kind', d.defaclobjtype::text,
      'grantee', CASE WHEN acl.grantee = 0 THEN 'PUBLIC'
                      ELSE pg_get_userbyid(acl.grantee) END,
      'privilege', acl.privilege_type) AS x
    FROM pg_default_acl d
    LEFT JOIN pg_namespace n ON n.oid=d.defaclnamespace,
         aclexplode(d.defaclacl) AS acl
  ) s
),
policies AS (
  SELECT COALESCE(jsonb_agg(jsonb_build_object(
    'table', schemaname||'.'||tablename,
    'name', policyname,
    'command', cmd,
    -- pg_policies renders the PUBLIC pseudo-role lowercase; the bundle spells
    -- it PUBLIC, and a policy naming no role is a policy naming PUBLIC.
    'roles', COALESCE((SELECT jsonb_agg(CASE WHEN x = 'public' THEN 'PUBLIC'
                                             ELSE x END)
                         FROM unnest(roles) AS x), '[]'::jsonb),
    'permissive', permissive = 'PERMISSIVE'
  ) ORDER BY schemaname, tablename, policyname), '[]'::jsonb) AS v
  FROM pg_policies
),
row_security AS (
  SELECT COALESCE(jsonb_agg(jsonb_build_object(
    'table', n.nspname||'.'||c.relname,
    'enabled', c.relrowsecurity,
    'forced', c.relforcerowsecurity
  ) ORDER BY n.nspname, c.relname), '[]'::jsonb) AS v
  FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
  WHERE c.relkind IN ('r','p') AND n.nspname NOT LIKE 'pg\_%'
    AND n.nspname <> 'information_schema'
    AND c.oid NOT IN (SELECT objid FROM excluded_ext WHERE classid = 'pg_class'::regclass)
),
extensions AS (
  SELECT COALESCE(jsonb_agg(jsonb_build_object(
    'name', e.extname, 'version', e.extversion,
    'schema', n.nspname) ORDER BY e.extname), '[]'::jsonb) AS v
  FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace
),
schemas AS (
  SELECT COALESCE(jsonb_agg(n.nspname ORDER BY n.nspname), '[]'::jsonb) AS v
  FROM pg_namespace n
  WHERE n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema'
),
tablespaces AS (
  SELECT (
    (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
      WHERE c.reltablespace <> 0 AND n.nspname NOT LIKE 'pg\_%'
        AND n.nspname <> 'information_schema')
    + (SELECT count(*) FROM pg_database d
        WHERE d.datname = current_database() AND d.dattablespace <>
              (SELECT oid FROM pg_tablespace WHERE spcname = 'pg_default'))
  ) AS n
),
heads AS (
  SELECT COALESCE(jsonb_agg(DISTINCT version_num ORDER BY version_num),
                  '[]'::jsonb) AS v
  FROM (@@VERSION_HEADS@@) hv
)
SELECT jsonb_build_object(
  'server_version_num', current_setting('server_version_num')::int,
  'database_bytes', pg_database_size(current_database()),
  'tablespace_objects', (SELECT n FROM tablespaces),
  'roles', (SELECT v FROM roles),
  'memberships', (SELECT v FROM memberships),
  'ownership', (SELECT v FROM ownership),
  'privileges', (SELECT v FROM privileges),
  'functions', (SELECT v FROM functions),
  'default_privileges', (SELECT v FROM default_privileges),
  'policies', (SELECT v FROM policies),
  'row_security', (SELECT v FROM row_security),
  'extensions', (SELECT v FROM extensions),
  'schemas', (SELECT v FROM schemas),
  'migration_heads', (SELECT v FROM heads)
)::text;
