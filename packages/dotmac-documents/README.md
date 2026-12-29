# dotmac-documents (retired, 28 December 2026)

**Retired: no app composes it** (the owner's word, 28 December; a left-over
record). The package, its tables, their rows and its upgrade steps stay; no step
drops or rewrites anything. Don't compose it again without his word. What
follows is the dated record of the module.

Tenant-controlled document identity, immutable content versions, exact-version
renditions, document-scoped access/collaboration, acknowledgements and a
Documents-owned lifecycle.

Bytes stay in `dotmac-files`; approval verdicts stay in `dotmac-approvals`;
scheduled wake-ups stay in `dotmac-durable-timers`; record retention, holds and
disposition stay in `dotmac-records`. This package imports none of them. A
product assembly passes opaque ids, checksums and typed observations across the
boundaries.

## A database that had the module

The upgrade finds `do_0002` and changes nothing of it. A kernel that records
modules taken out of an application's list (`module_states`) refuses the next
upgrade and the start only for a database that such a kernel had upgraded while
the module was still listed. For that database, stop the servers and run once,
with `MIGRATION_DATABASE_URL` (the upgrade login) and `MODULE_COUNTER_URL` (the
counting login) set:

```
python -m dotmac_kernel.removal documents --apply --by NAME
```

`NAME` is the person doing it. No row is deleted.
