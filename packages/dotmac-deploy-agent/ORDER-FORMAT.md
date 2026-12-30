# Deploy orders and reports, `v1`

The one reference for the control plane, the agent and the engine. Unreleased, so
`v1` is changed in place: change this page first, then the code. Unknown fields
are refused on both sides.

## Envelope, requests and endpoints

- Order: `{"payload": base64, "signature": base64}`. The payload is one JSON
  object; the signature is Ed25519 over `dotmac.deployment-order/v1\n` + the
  payload bytes.
- Every request carries `X-Dotmac-Server`, `X-Dotmac-Time`,
  `X-Dotmac-Signature`: Ed25519 over `dotmac.agent-request/v1\n` + method, path,
  time and body SHA-256, joined by newlines.
- `POST /agent/v1/enrol` `{code, public_key, agent_version}` returns
  `{server_id, order_keys}`. `/agent/v1/poll` takes the contact report and
  returns `{orders}`. `/agent/v1/reports/step` and `/agent/v1/reports/finish`
  take reports. 400, 409 and 422 set a report aside; anything else keeps it.
- Order key fingerprint: `sha256:` + SHA-256 of the raw public key.

## Order: every field is present, unused ones are `null` or empty

| Field | Rule |
|---|---|
| schema | `dotmac.deployment-order/v1` |
| server_id | UUID; the only server that may carry it out |
| order_number | the larger of (last + 1) and the time in seconds, so it rises for ever. A lower number, or the same number with other content, is refused. The same order again is answered with where it stands and never run twice. More than a day ahead of the server clock is refused |
| deployment_id | UUID; empty for `update_agent` |
| environment | 1 to 32 of `a-z 0-9 -`, starting with a letter; empty for `update_agent` |
| operation | `report`, `prepare`, `deploy`, `try_again`, `go_back`, `restore`, `back_up`, `rehearse_backup`, `confirm`, `update_agent` |
| image | `name@sha256:<digest>`; only prepare, deploy, try_again, update_agent |
| source_commit | 40 hex, with `image`; compared with the image label and the build signature |
| expected_running_image | must match what runs; `null` means nothing runs |
| desired_revision | integer |
| values | object, only filled for prepare, deploy, try_again. Single-line texts, names the image declares as non-secret values |
| prepare_id | deploy and try_again: the prepare the person saw |
| closes_app | deploy and try_again: what the person was told |
| confirm_seconds | deploy and try_again: how long a person has to confirm, 0 (nobody has to) to 86400 |
| backup_ref | restore only |
| issued_at, not_after | ISO times with zone; 15 minutes to start |

`go_back` and `restore` use the values recorded with the version returned to. A
prepare ends after 24 hours, or when the running version changes, or when a
deploy, try_again, go_back or restore starts.

## Reports

Step: `order_number`, `step`, `state` (`started`, `done`, `failed`, `skipped`),
`time`.

Finish, all fields always present:

| Field | Meaning |
|---|---|
| order_number | the order answered |
| result | `succeeded`, `failed_unchanged`, `went_back`, `needs_choice` (app closed, a person chooses try_again or restore), `abandoned` (not known how it ended), `refused` |
| code | only with `refused` |
| database_changed | boolean; `false` only when shown unchanged |
| database | `unchanged`, `changed`, `cannot_tell`; `database_changed` is true for the last two |
| restore_loses_work_since | time of the backup a restore would use, or `null`; work after it is lost by a restore |
| confirm_by | a successful deploy that waits for `confirm`: until when, else `null` |
| running_image | what serves when the order ends; `null` when nothing does or unknown |
| backup_ref, backup_time | the backup this deploy or back_up took |
| reopened_at | when a closed app opened again |
| prepare_id, closes_app, measured, free_space | only after a successful prepare |

Confirming: an open deploy with `confirm_seconds` is reported `succeeded` with
`confirm_by`. A `confirm` order in time keeps it. Otherwise the server goes back
by itself, control plane reachable or not, and reports the **same order number
again**, `went_back`, every other field unchanged. Until then the server takes no
prepare, deploy or restore (`awaiting_confirm`); `go_back` is allowed. A closed
deploy is never waited for: it cannot be undone by going back.

The control plane may withdraw an order only while it has not handed it out.

Contact, every 15 seconds: `agent_version`, `free_disk`, `free_memory`,
`running` (image per environment; an environment closed for a choice is left
out). Tool output, values and secrets are never in a report.


`backups` (may be left out) maps an environment to `{checked_at_epoch,
datasets: {name: [problem codes]}}`, read from
`<state_dir>/backup-status/<environment>.json`, the status file of the backup
check (`backup-health --status-file`). Rehearsal problems are among the codes.