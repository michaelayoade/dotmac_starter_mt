# Compatibility - dotmac-reporting

Version `0.1.0a1` requires `dotmac-kernel>=0.1.0a111`. That is the first kernel
whose namespace ledger allocates `reporting` (`mod_reporting`, prefix `rp`, branch
`reporting`); a107 has no such row, so an assembly built on a107 cannot compose
this module. Tenant-only; not composed by Starter.

## What the code uses (all present in 0.1.0a107)

`dotmac_kernel.cache.TenantScope`, `dotmac_kernel.models` (`Base`, `Tenant`,
`TimestampMixin`, `uuid_pk`), `dotmac_kernel.namespaces` (`module_schema`,
`schema_table_args`), `dotmac_kernel.modules.ModuleManifest`,
`dotmac_kernel.prerequisites`, `dotmac_kernel.migrations.verify`, and
`dotmac_kernel.transactions.conflict_savepoint` (never `dotmac_kernel.db`).

The whole suite (35 tests, including migrations, row security, triggers and
concurrency on PostgreSQL) was run once with the a107 kernel and once with
a112+dev; both passed.

## What is not available before a111

Only the namespace allocation: `module_schema("reporting")` and the `rp` prefix
are valid strings on a107, and the migrations run, but the kernel's ledger
(`MIGRATION_OWNER_LEDGER`) has no owner row for them, so an assembly that checks
the ledger refuses the module. Nothing else in the package needs a newer kernel.
