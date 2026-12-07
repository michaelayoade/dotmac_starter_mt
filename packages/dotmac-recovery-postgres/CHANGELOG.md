# Changelog — dotmac-recovery-postgres

## 0.1.0a1 — unpublished

First source. Declared and **not** published: no tag, no release record.

- `capture`: snapshot-consistent, attended, read-only; age-encrypted bundle and
  custody record.
- `verify-restored`: read-only comparison of a named database with a bundle.
- `RecoveryEffects` over the docker CLI (no network, label/prefix/deny-list
  guard) and `build_recovery_session`.
- One `execution_bindings` entry point, for a dedicated environment only.
- Not included: the rehearsal admission provider (S4).
