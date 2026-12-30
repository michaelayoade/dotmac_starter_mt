# Changelog

## Unreleased — signed orders instead of the lease and secret path

- Orders carry `confirm_seconds`; a deploy nobody confirms goes back and is
  reported again as `went_back`.
- Finish reports say `database` (`unchanged`, `changed`, `cannot_tell`) and
  `restore_loses_work_since`; an abandoned deploy no longer claims the database
  is unchanged. The order format is on one page, `ORDER-FORMAT.md`.

Breaking.

- The contact report carries `backups`, the backup check's results (not tested).

- Fetches `dotmac.deployment-order/v1` orders and drives `dotmac-deploy app`.
- `dotmac-server` commands; a launcher that takes back a bad agent update.
- The settled order and report format: every order is answered, the same order
  delivered again gets its answer again, and a contact report goes every 15
  seconds.
- Needs `dotmac-deploy app carry-out` from the engine, which runs apart from the
  agent. Older agents are refused; one stuck order blocks only its app;
  `enroll --key` takes the order key's whole fingerprint in place of the short
  number; `resume`, `close` and `agent-go-back` on the server.
- **Removed:** OpenBao, host leases, attestation, image transfer, role jobs,
  dispatch envelopes, the legacy env bridge and the vendored target-API contracts.

## 0.1.0a1 (unreleased)

- New package. Lane A: product-neutral launcher, HTTPS signed fetch and
  observation return, canonical params.env render and post-run classification,
  D1 secret_id delivery, OpenBao Agent config install, M11 legacy copy, refusal
  matrix. Lane B: transfer, lease client, reconcile observation, packaging.
- Conforms to the agent contract ruling: unpadded base64url wire and three-segment
  paths, Control-signed dispatch plus plan snapshot, AppRole delivery with a
  wrapping-token lookup, no chown, no HCL renderer, skopeo `--preserve-digests`.
- Vendors Control's `contract/target_api_v1.json` byte-identical (sha256
  `2e02f2ca295ee531d819d8c09aa7887ed4801c6272e60dd8b2c151d21929a907`, Control a18
  #76 at 24b24416; final for v1) and replays every vector through the agent's own functions;
  secret-shape rules are Control's, ported rule for rule.
- Role jobs (REVIEW-import-jobs A3-A13, Foundation runs them): the signed
  `run_job` plan (`dispatched_job`, window, argv digest), a metadata-only job mint
  tracked from unwrap, render-once file checks, per-job params digest (never
  `params.env`), purge on every exit and at agent start, no seal/restore for job
  roles. The Foundation entry call is refused (`foundation_job_entry_unavailable`)
  until Michael approves that increment.
- Vendors Control's `contract/target_api_v2.json` beside v1 (sha256
  `2ffcccdc2e74054ef6ff1496671c951aceaecc70e41de17b75545c4768d4c2a4`, PROVISIONAL:
  Control CI on 708e726f was not green). The PoP-signed agent observation envelope
  (`target_api_version = 2`, default stays 1 until every v2 vector passes on CI), the
  `deploy_binding` split-lease, job and image-source checks, and kind `job`.
- Execution inputs (WP10a sweep a32551c2, AB-6 f1b527e1; agent still unreleased):
  the fixed governed `foundation_argv` (AB14: closed vocabulary, exactly one each of
  `--target`, `--authorization`, `--provider dotmac-control-plane`, no
  `--previous-image` or `--skip-backup`); the attended release drop verified before
  any lease and installed atomically for Foundation (AB6-A); the read-only
  `observe-prestate` subcommand and the pre-spend `execution-plan` digest check
  (AB8-A/P); receive, verify and write the `--authorization` pair from
  `dotmac.deploy_target_materials/2` (AB9-A, vectors pending Control a19); the
  generic host attester and presentation through a sign-only OpenBao transit key
  (AB10-A, optional `[attester]` config table).
- Vendors Control a19's `contract/target_api_v3.json` byte-identical (sha256
  `7a69eb07227f1e8165997662f1375a50303c7e658d6a87fb36f315c65d80c3f7`, Control #78 at
  b821bfb1; DRAFT until a19 is released) and replays every section: the genuine pair,
  all materials cases, all verification cases, the denied-key forms, key reuse and the
  execution-facts schema. Documented divergences: expiry needs the run budget on top,
  and the 60 s dispatch skew is tolerated.
- Not published and not enrolled in any release lane.
