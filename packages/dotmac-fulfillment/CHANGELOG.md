# Changelog

## 0.1.0a3 — unreleased

- HELD, unreleased: not to be published until its first named participant (the
  Sub money refund leg) exists and a fresh release go is given (2026-11-30).
- Adopt `dotmac-durable-timers` (the durable-timers job runner): the
  manifest dependency on `durable_timers` is now pinned `==0.1.0a4` in
  `.github/release-modules.json` (it was `==0.1.0a3`; 0.1.0a4 adds the
  function search_path hardening revision). Released only after the kernel
  0.1.0a111 and durable-timers 0.1.0a4 tags exist (release gate K). This
  package stays unpublished and held.
- No schema change: no new migration and no model, contract or behaviour
  change in this package; the version moves to declare the adopted dependency.

## 0.1.0a1 — 2026-08-19

- Add the tenant-only fulfillment saga, step, attempt, outcome, compensation,
  convergence, participant-registry, migration, and public contract surfaces.
- Schedule durable re-observation with every dispatch and every uncertain
  participant/compensation outcome, so lost callbacks converge without a local
  reaper or retry loop.
- Add a derived repair-attention reader plus explicitly authorized and audited
  redrive, compensation, and reviewed-terminal commands. Repair appends new
  evidence and never rewrites a recorded attempt or receipt.
- Extend the kernel provisioning participant port with explicit scope,
  manifest-owned participant identity, asynchronous outcome envelopes, and
  participant-decided compensation.
