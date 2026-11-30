# Compatibility

- Requires `dotmac-deployment-foundation >=0.4.0a1`. It relies on
  `recovery.build_manifest`, `verify_recovery`, `refuse_identity_stripping`,
  `RecoveryEffects`/`RecoverySession`/`RestoreTarget`, and
  `ExecutionBindings.build_recovery_session` as they exist at that version.
- Behaviour that depends on a Foundation change not yet released: Foundation
  currently destroys a rehearsal target only on an adjudicated DESTROY. The
  documented contract (the CLI help: it "creates and destroys its OWN isolated
  target") is destruction on every exit; that is a separate Foundation change
  (S1). This package implements `destroy_target` fully and relies on the
  executor to call it.
- PostgreSQL: 16 is exercised in CI. Membership INHERIT/SET options are read
  per-membership on 16 and derived from `rolinherit` earlier.
- Tools on `PATH` (or named in config): `age`, `docker`. Inside the serving
  container: `psql`, `pg_dump`, `pg_dumpall`.
- Install only into a dedicated rehearsal environment; a second distribution
  declaring `dotmac_deployment_foundation.execution_bindings` makes Foundation
  discovery refuse every deploy dispatch.
