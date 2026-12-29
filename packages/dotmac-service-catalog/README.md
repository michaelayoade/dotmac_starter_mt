# dotmac-service-catalog: retired (27 December 2026)

Taken out of the active composition. Nothing installs, composes, releases or
develops it. Plan families, plans and offers, pricing and effective dates belong
to `dotmac-subscriptions`; technical service specifications are deferred until a
real consumer needs versions of their own (ADR 0058, amended). It is not rebuilt
by itself.

## What stays here, and why

- `src/dotmac_service_catalog/migrations/versions/sc_0001_technical_catalog.py`,
  byte for byte as released in `dotmac-service-catalog-v0.1.0a1`. A database
  that ran it needs it to upgrade and to start. `app/example/alembic.ini` still
  lists it, so a new example database also builds the seven tables, empty.
- This notice, the changelog and the extraction dossier.

The schema `mod_svc_cat`, the revision prefix `sc`, the branch and module code
`service_catalog` stay allocated in the kernel's ledger. The source is in Git and
at the tag. Add no file under `src/`: a new module takes its own name.

## Tables that exist

No step drops them. Before anyone proposes that, a person with the upgrade login
(a login held by row security reads an empty result and proves nothing) runs this
read-only query. Every `rows` must be 0:

```sql
BEGIN TRANSACTION READ ONLY;
SELECT current_user, rolsuper OR rolbypassrls AS sees_every_company
  FROM pg_catalog.pg_roles WHERE rolname = current_user;  -- must be true
SELECT 'plan_families' AS table_name, count(*) AS rows FROM mod_svc_cat.plan_families
UNION ALL SELECT 'plan_family_versions', count(*) FROM mod_svc_cat.plan_family_versions
UNION ALL SELECT 'service_specifications', count(*) FROM mod_svc_cat.service_specifications
UNION ALL SELECT 'service_specification_versions', count(*) FROM mod_svc_cat.service_specification_versions
UNION ALL SELECT 'characteristic_definitions', count(*) FROM mod_svc_cat.characteristic_definitions
UNION ALL SELECT 'service_specification_characteristics', count(*) FROM mod_svc_cat.service_specification_characteristics
UNION ALL SELECT 'eligibility_input_definitions', count(*) FROM mod_svc_cat.eligibility_input_definitions;
ROLLBACK;
```

Rows, or a count nobody could take, mean the tables stay. Removing them is
Michael's decision.

## A database that had the module

The upgrade finds `sc_0001` and changes nothing of it. A kernel that records
modules taken out of an application's list (`module_states`) refuses the next
upgrade and the start only for a database that such a kernel had upgraded while
the module was still listed. For that database, stop the servers and run once,
with `MIGRATION_DATABASE_URL` (the upgrade login) and `MODULE_COUNTER_URL` (the
counting login) set:

```
python -m dotmac_kernel.removal service_catalog --apply --by NAME
```

`NAME` is the person doing it. It works from the database alone, so also with the
new version. It marks the module off; no row is deleted.
