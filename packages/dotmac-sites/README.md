# dotmac-sites (retired, 28 December 2026)

**Retired: no app composes it** (the owner's word, 28 December; a left-over
record). The package, its tables, their rows and its upgrade steps stay; no step
drops or rewrites anything. Don't compose it again without his word. What
follows is the dated record of the module.

`dotmac-sites` owns tenant site/page identity, immutable page revisions,
immutable composed site revisions, navigation, SEO, redirects and which
revision is ready for release.

It does not own stored bytes, form submissions, publication schedules or
outcomes, hosting, provider identity, credentials, domains, DNS, certificates,
analytics or Leads. File and form references are opaque. A local renderer
consumes the immutable `SiteReleaseV1`; a later assembly adapter may pass that
same value to `dotmac-publishing`, while Integrator alone performs remote I/O.

The package is tenant-only. Its independent `si` lineage owns five tables in
`mod_sites`, all with forced RLS. Revision evidence is protected by database
immutability triggers. Services require an explicit `TenantScope`, mutate and
flush within the caller's transaction, and never commit or roll back.

The greenfield proof and adoption gates are recorded in
[`EXTRACTION.toml`](EXTRACTION.toml) and the
[sites dossier](../../docs/inventories/sites-extraction-dossier.md).

## A database that had the module

The upgrade finds `si_0001` and changes nothing of it. A kernel that records
modules taken out of an application's list (`module_states`) refuses the next
upgrade and the start only for a database that such a kernel had upgraded while
the module was still listed. For that database, stop the servers and run once,
with `MIGRATION_DATABASE_URL` (the upgrade login) and `MODULE_COUNTER_URL` (the
counting login) set:

```
python -m dotmac_kernel.removal sites --apply --by NAME
```

`NAME` is the person doing it. No row is deleted.
