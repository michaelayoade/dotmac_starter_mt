# dotmac-recovery-postgres

A generic, product-neutral package that produces and rehearses a **PostgreSQL
recovery bundle** (`PostgresRecoveryBundle.v1`) for any deployment whose
descriptor declares a `[database]` contract. It depends on
`dotmac-deployment-foundation` and uses its types and decisions only; it never
re-implements a check. Deployment-specific values (container names, database
names, paths, the product's application environment) are typed parameters in one
root-owned installation config rendered at ship time, never package code.

**Unpublished.** This distribution is declared and not released: no tag, no
release record, no catalogue entry. It installs only into a dedicated rehearsal
environment (below).

## What it does

| Part | Command / seam | Touches the serving database |
|---|---|---|
| Capture | `dotmac-recovery-postgres capture` | read-only, attended, snapshot-consistent |
| Verify | `dotmac-recovery-postgres verify-restored` | read-only |
| Restore rehearsal effects | Foundation `restore-rehearsal --execute` via `build_recovery_session` | never |

### Capture (`capture`)

Dry run by default; `--apply` writes. Runs as root over `docker exec` into the one
configured serving container as the database superuser on the local socket
(Q16). Steps: a `REPEATABLE READ READ ONLY` transaction exports a snapshot; the
catalogue is read inside it; `pg_dump -Fc --snapshot=<id>` (no
identity-stripping flag); `pg_dumpall --globals-only --no-role-passwords`
filtered to the role closure the database needs (other products' roles on a
shared cluster are dropped, superusers excluded and reported); component digests
over the plaintext; Foundation `build_manifest`; each component age-encrypted;
a custody record. Refuses when a configured in-flight marker exists or queue
directory is non-empty, or free disk is below 3x the database size.

### Bundle and custody

```
<bundle_root>/<manifest-digest-hex>/
    manifest.json            Foundation's canonical manifest
    custody.json             RecoveryBundleCustody.v1
    components/<name>.age    13 age ciphertexts (one per required component)
```

The custody record holds ciphertext SHA-256 per file, the serving DB image ID
(the rehearsal target is built from exactly that, never pulled), the product
image, tool versions, capture time, and the superusers excluded. It holds no
secret. The bundle root is root-owned, `0700`, files `0600`, and is never
copied off the host. **This package never writes a key**: the caller supplies an
age recipients file to encrypt and an identity file to decrypt (the identity
lives in OpenBao KV; Q15).

### Rehearsal effects

`build_recovery_session(spec, manifest)` locates the bundle under the configured
root only by manifest digest (refusing a manifest not equal to the stored one),
re-hashes every ciphertext and every plaintext before any container exists, and
returns `RecoveryEffects` over the docker CLI:

- every object carries label `dotmac.recovery_rehearsal.run=<run_id>` and name
  prefix `dr-rehearsal-<run_id>-`; any argv acting on anything else, or on a
  deny-listed name, is refused before a process starts; no `pull`, no
  `-p/--publish`;
- target image is the serving DB image ID, `--network none`, resource limits,
  scram on every host rule (never `trust`), a random bootstrap password in a
  `0600` env-file under `/run` deleted after start;
- the application joins the target's network namespace: loopback only, no
  egress; web role only; readiness is a probe that must print the database role
  it connected as, and that must be the descriptor's `tenant_app` role.

### Entry point and the dedicated environment

One `dotmac_deployment_foundation.execution_bindings` entry point
(`recovery-rehearsal`). Foundation discovery refuses every deploy dispatch when
two distributions declare that group, so **install this only in a dedicated
rehearsal environment, never in an agent's Foundation environment**. Guarded two
ways: an architecture test pins that no other manifest depends on this package,
and every command here refuses to run where another distribution declares the
group.

`bindings()` sets only `build_recovery_session`. The rehearsal admission provider
is deliberately absent (S4, its own security design): until it exists
`restore-rehearsal --execute` refuses with zero effects.

### G-8 (idle) and the quiescence paths

The package cannot read a deployment agent's lease. It checks only what the
filesystem can say: `must_be_absent` (in-flight markers) and
`must_be_empty_dirs` (queue directories), and `capture --apply` REFUSES when
neither is configured. The install config sets those paths, and the drill
packet reads G-8 (including the lease) immediately before `capture --apply`.

### Custody checks

The recipients file must be owned by the trusted owner, not group/world
writable, and hold exactly one native X25519 age recipient (no plugin recipient). That
recipient is passed to `age -r` by value, so the file is never re-opened, and is
recorded in the custody record. The identity's directory must be private. The identity file must be owned by the trusted owner with no
group/other access. Run-time env-files live in a private `0700` subdirectory of
`run_dir`. `pg_dump` and the catalogue session carry a lock timeout
(`capture_lock_wait_timeout_seconds`, default 60). `verify-restored` requires
`--descriptor` or an explicit `--no-isolation-checks`, which it prints.

## Installation config

`/etc/dotmac-recovery-postgres/config.toml`, owned by root and not group/world
writable (refused otherwise). `schema = "RecoveryPostgresConfig.v1"`. Keys:
`bundle_root`, `serving_container`, `serving_denylist`, `database`, `superuser`,
`migration_version_tables`, `age_binary`, `docker_binary`, `recipient_file`,
`identity_file`, `run_dir`, `rehearsal_cpus`, `rehearsal_memory`,
`rehearsal_pids`, `ready_timeout_seconds`, `must_be_absent`,
`must_be_empty_dirs`, `capture_disk_factor`, `app_env` (templates over
`{db_host} {db_port} {db_name} {runtime_role} {runtime_password}`),
`app_command`, `readiness_command`. Nothing is read from argv, the environment
or a request.

## Not carried, by design

Database-level ACLs and settings of roles outside the closure are not part of a
custom-format dump and are not carried; a database using a non-default
tablespace is refused (the bundle records only the explicit `none` decision).
