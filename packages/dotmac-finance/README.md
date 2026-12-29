# dotmac-finance: retired (27 December 2026)

Taken out of the active composition. Nothing installs, composes, releases or
develops it. `dotmac-assets` is the only owner of fixed-asset values: cost,
write-off, impairment, revaluation, book value and disposal (ADR 0048,
superseded). Accounting owns the journal. It is not rebuilt by itself.

## What stays here, and why

- `src/dotmac_finance/migrations/versions/fn_0001_asset_accounting.py`, byte for
  byte as released. A database that ran it needs it to upgrade and to start.
  `app/example/alembic.ini` still lists it, so a new example database also
  builds the six tables, empty.
- This notice, the changelog and the extraction dossier.

The schema `mod_finance`, the revision prefix `fn`, the branch and module code
`finance` stay allocated in the kernel's ledger. The source is in Git and at the
tags. Add no file under `src/`: a new module takes its own name.

## Tables that exist

No step drops them. Before anyone proposes that, a person with the upgrade login
(a login held by row security reads an empty result and proves nothing) runs this
read-only query. Every `rows` must be 0:

```sql
BEGIN TRANSACTION READ ONLY;
SELECT current_user, rolsuper OR rolbypassrls AS sees_every_company
  FROM pg_catalog.pg_roles WHERE rolname = current_user;  -- must be true
SELECT 'asset_books' AS table_name, count(*) AS rows FROM mod_finance.asset_books
UNION ALL SELECT 'depreciation_runs', count(*) FROM mod_finance.depreciation_runs
UNION ALL SELECT 'depreciation_lines', count(*) FROM mod_finance.depreciation_lines
UNION ALL SELECT 'accounting_events', count(*) FROM mod_finance.accounting_events
UNION ALL SELECT 'accounting_consequences', count(*) FROM mod_finance.accounting_consequences
UNION ALL SELECT 'accounting_consequence_lines', count(*) FROM mod_finance.accounting_consequence_lines;
ROLLBACK;
```

Rows, or a count nobody could take, mean the tables stay. Removing them is
Michael's decision.

## A database that had the module

The upgrade finds `fn_0001` and changes nothing of it. A kernel that records
modules taken out of an application's list (`module_states`) refuses the next
upgrade and the start only for a database that such a kernel had upgraded while
the module was still listed. For that database, stop the servers and run once,
with `MIGRATION_DATABASE_URL` (the upgrade login) and `MODULE_COUNTER_URL` (the
counting login) set:

```
python -m dotmac_kernel.removal finance --apply --by NAME
```

`NAME` is the person doing it. The module keeps money and says what is still open
in it: a depreciation run calculated and not posted, or a book still active,
stops the removal, and that is right. No row is deleted.
