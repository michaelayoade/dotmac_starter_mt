-- The "serving" database of the Docker rehearsal. Every name is synthetic.
-- It carries, on purpose, every kind of fact the bundle exists to keep:
--   a NOINHERIT role, a membership, FORCE RLS with a policy, default
--   privileges, a SECURITY DEFINER routine, an extension, a column ACL and two
--   migration heads - plus a role belonging to ANOTHER product on the same
--   cluster (unrelated_role), which the bundle must not carry.
CREATE ROLE rb_admin LOGIN BYPASSRLS CREATEROLE;
CREATE ROLE rb_app LOGIN;
CREATE ROLE rb_group NOLOGIN;
CREATE ROLE rb_disp LOGIN NOINHERIT;
CREATE ROLE other_reader LOGIN;
CREATE ROLE unrelated_role LOGIN;
GRANT rb_group TO rb_app;
GRANT rb_admin TO rb_disp;
CREATE SCHEMA ops AUTHORIZATION rb_admin;
CREATE EXTENSION IF NOT EXISTS pgcrypto;
GRANT CREATE ON SCHEMA public TO rb_admin;
SET ROLE rb_admin;
CREATE TABLE public.tenants (id int PRIMARY KEY, name text);
CREATE TABLE public.platform_admins (id int PRIMARY KEY, note text);
CREATE TABLE ops.jobs (id int PRIMARY KEY, owner_id int);
INSERT INTO public.tenants VALUES (1, 'alpha-row-value'), (2, 'beta-row-value');
INSERT INTO public.platform_admins VALUES (1, 'root-row-value');
ALTER TABLE public.tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.tenants FORCE ROW LEVEL SECURITY;
CREATE POLICY tenants_p ON public.tenants FOR ALL TO rb_app USING (id = 1);
GRANT SELECT, INSERT ON public.tenants TO rb_app;
GRANT SELECT ON ops.jobs TO rb_group;
GRANT USAGE ON SCHEMA ops TO rb_group;
GRANT SELECT (id) ON public.platform_admins TO other_reader;
REVOKE ALL ON public.platform_admins FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE rb_admin IN SCHEMA public GRANT SELECT ON TABLES TO rb_group;
CREATE FUNCTION public.definer_fn() RETURNS int LANGUAGE sql SECURITY DEFINER AS $$ SELECT 1 $$;
REVOKE ALL ON FUNCTION public.definer_fn() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.definer_fn() TO rb_disp;
CREATE TABLE public.alembic_version (version_num varchar(32) PRIMARY KEY);
INSERT INTO public.alembic_version VALUES ('head_a'), ('head_b');
RESET ROLE;
