# dotmac-records

Tenant records-management authority after an explicit declaration of one exact
document version or domain artifact. It owns immutable file-plan and retention
definitions, trigger observations, legal holds, preservation/custody evidence
and disposition authorization.

The source domain keeps business meaning. `dotmac-files` keeps bytes and acts
only on a Records authorization. Approvals and Durable Timers remain separate
owners and are composed through typed observations/requests.

## Recycle bin

Records that other modules declare to `records.record_type` can be deleted,
restored and removed for good.

- PostgreSQL hides deleted rows: one restrictive row policy per marked table,
  added with the marker columns by
  `dotmac_kernel.migrations.recycle_bin.add_deletion_marks`. SQLite has no row
  policies, so SQLite tests cannot show that anything is hidden; the proof is
  `tests/test_records_bin_pg.py`.
- Every bin command refuses a database where a marked table has no such policy,
  or a sign-in that bypasses row security (`app_admin`, a superuser). Such roles,
  and `SECURITY DEFINER` functions they own, still see deleted rows.
- Only the bin opens the policy. Tables need `id` and `tenant_id`, so
  control-plane tables cannot use the bin. Setting the tenant also closes it.
- Only the record's own table is marked. Its child tables follow it by policy
  (`add_follow_policy`, named in `RecordTypeSpec.children`): hidden with it, and
  closed to new rows.
- A hold counts when a held declared record's source id contains the id of any
  part of the record: itself, a child row, or what the handler's `parts` names
  (its files). `<id>` and `kind:<id>` both work.
- The daily removal is the `bin_remove_due` job. It needs durable timers in the
  application. The limit per run is a setting (100 by default).
- A message queued for a record before it was deleted is still delivered. Its
  consumer finds no record (reads return nothing, updates change no row) and
  must treat that as nothing to do. Content already copied into the message is
  still sent, and nothing sent outside the app can be pulled back.
- A transaction that had already loaded a record when it was deleted can still
  see it until it ends; it cannot save it.

