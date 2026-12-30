# dotmac-deployment-foundation

One build-and-deploy facility for every Dotmac product assembly. A product
declares `deploy/product.toml` and nothing else; the Compose file, the ingress
site, the collector configuration, the alert rules and the ordered deployment
plan are all rendered or derived from it.

Decision: [ADR-0070](../../docs/adr/0070-deployment-is-a-stateless-versioned-foundation.md).
Sources and defect list: [`EXTRACTION.toml`](EXTRACTION.toml) and
[`docs/inventories/deployment-foundation-sources.md`](../../docs/inventories/deployment-foundation-sources.md).

## What it is

A **universal facility**: no `ModuleManifest`, no models, no migrations, no
lineage, no tenant, and **zero runtime dependencies** — not the kernel, not
SQLAlchemy, not FastAPI, not Jinja, not a YAML library. Standard library only.

That is the same shape `dotmac-ui` holds and it exists for the same reason: a
build runner rendering a Compose file has no database and no web framework, and
must not acquire them in order to validate a descriptor. Two import-linter
contracts hold the boundary in both directions.

The plan is DATA and the executor talks to an injected `Effects` provider.
The library has no implicit runtime. Mutating CLI paths require an
`ExecutionGrant` issued for `FoundationExecutionPlanV3` from a Control V2
authorization+dispatch pair by startup-fixed assembly composition. Historical
V1 receipts and V1/V2 execution plans remain parseable but cannot authorize
an executor. The V3 plan binds the exact candidate wheel digest, target,
controller fingerprint and Control/Fleet-resolved host enrolment coordinates;
the Foundation reobserves these before effects. F2 host-source admission
remains the independent installed-source gate. Its authenticated host ID,
installed signer fingerprint and root-version UUID must agree exactly with
the V3 plan and fresh provider observation before effects. Effects has no
authenticated target identity of its own: trusted CP code composes provider,
admission and effects as one bundle. Immediately before effects, the same
startup-fixed provider revalidates current approval standing and atomically
consumes Control's dispatch, returning only after its external transaction
commits. Foundation checks the frozen original pair, V3 plan, fresh context,
F2 trace and expiry before that call; it performs no fallible checks after
commit. The deterministic `control-dispatch:<dispatch_id>` key locates
Control's committed ledger if the process crashes before local evidence. This defines the provider contract,
not evidence that CP has implemented it yet. This design makes twenty failure cases (wrong digest, failed
backup, corrupt backup, candidate never ready, a maintenance-required release
attempted online) ordinary unit tests instead of disposable-VM exercises. A
gate that has never been shown to fire is a gate nobody should trust.

## Quick start

```bash
dotmac-deploy validate                     # parse and check the descriptor
dotmac-deploy render -o deploy/rendered    # write every asset
dotmac-deploy render --check -o deploy/rendered   # fail on any difference
dotmac-deploy plan                         # the ordered plan, gates marked
dotmac-deploy preflight                    # only the steps that mutate nothing
dotmac-deploy backup                       # the policy, and what "verified" means
dotmac-deploy restore-rehearsal            # what a restore PROOF requires
dotmac-deploy recovery-bundle              # the bundle contract, or adjudicate one
dotmac-deploy image-audit REF --inspect i.json --history h.json --layers l.txt
dotmac-deploy observe --deployment-id 42 --host web1   # the resource stamp
dotmac-deploy ingress-policy               # declared exposure, plans, digest
dotmac-deploy ingress-policy --format digest      # what a plan carries
dotmac-deploy exposure-verify --sockets ss.txt --iptables-v4 f.txt
dotmac-deploy exposure-apply                      # DRY RUN unless --execute
dotmac-deploy drift --observed observed.json
dotmac-deploy rollback --previous-image sha256:...     # or why it is refused
```

Exit codes are a contract: `0` ok, `1` refused (a gate said no, a check found
drift), `2` usage.

## The descriptor

`ProductDeploymentSpec.v1` and `.v2` hold **material names and approved pointers, never
secret values** — refused at parse time, not at review time. Unknown keys are
refused rather than ignored, because a typo in `read_only` that silently
disables a read-only filesystem is exactly the defect this facility removes.

Refusals worth knowing before you write one:

| Refused | Why |
|---|---|
| an image reference that is a tag | build once, promote the digest; a bare `docker compose up -d` against a tag once downgraded a production deployment by five weeks |
| a runtime role holding the migration owner material | that role could create, alter and drop any table for the life of the deployment |
| liveness and readiness at the same path | one of them is then wrong: liveness must not touch a dependency, readiness must fail when one is down |
| an ingress role with no readiness probe | a candidate with no readiness gate is handed traffic on a timer |
| `static = "volume"` | static assets belong to the image digest; a bind mount is how a host came to serve a different tree from its image |
| a websocket or SSE route with a read timeout under 300s | the proxy silently severs the stream and it looks like an application bug |
| `no_new_privileges = false` | there is no deployment shape that needs it |
| a relaxed security default with no declared `[[roles.security.exceptions]]` | the grant may stay; the silence may not |
| a postgres backup dataset that does not verify `schema` | a restore producing an empty database passes every other check |
| a recovery bundle missing any of its thirteen components | a database-only dump restores 45 tables and 23 policies and has no roles, no grants and no isolation - it reads as recovered |
| `--no-owner` / `--no-privileges` when the product declares `[database]` | the flags delete the ownership and ACL evidence at CAPTURE, after which no downstream check can notice |
| both `app_direct_shipping` and `logs` | every line stored twice, every rate threshold silently doubled |
| a published port with no `exposure` or no `address_family` | a short-form publish spawns one `docker-proxy` PER FAMILY, so a descriptor silent about IPv6 gets IPv6 anyway — and the `ip6tables DOCKER-USER` rules written to cover it are measurably inert |
| the removed `bind` field | an ignored value reads, in a diff, exactly like an honoured one |
| a wildcard bind, a hostname, an IPv4-mapped address, or an unresolved `${...}` reaching admission | `"${VM_BIND:-127.0.0.1:}8428:8428"` reads as loopback and becomes a wildcard the moment somebody sets `VM_BIND` without the trailing colon |
| an IP literal or CIDR anywhere in the descriptor, `trusted_proxies` included | a source set is a NAME the deployment-control plane resolves; topology in Git goes stale with nothing failing |
| a control no available provider enforces (`authentication = "bearer"` on a raw socket) | a control nothing enforces is worse than an absent one, because it reads as present in every review after this one |
| a role publishing a port its own edge already routes to | the edge publishes that upstream on loopback itself; a second declaration only makes the application reachable AROUND the edge |

## Layout

```
spec.py          strict ProductDeploymentSpec.v1/v2 readers; v2 adds typed,
                 digest-bound database catalogue coordinates without changing v1
ingress.py       IngressPolicy.v1 — exposure vocabulary, address admission,
                 the provider capability matrix, the derived firewall rule
policy.py        the IngressPolicy.v1 section and the provider-neutral edge
                 and firewall plans
document.py      DeploymentDescriptorDocument.v1 — the canonical projection
                 an authorization binds to, and the digest over it
exposure.py      apply the plan under the lock, re-observe the host, and
                 refuse a probe taken from inside the allowlist
providers/       ExposureEffects against a real host; a rollback restores
                 only what the transaction changed, never a whole chain
secrets_guard.py the descriptor holds names, never values (ADR-0009)
render/          deterministic text emitters: compose, nginx
alerts.py        64 common infrastructure alerts + the product's own
telemetry.py     resource attributes, deployment annotations, collector config
image/           the hardened OCI contract, audited against `docker inspect`
engine/          the plan as data, the executor, the exclusive lock
providers/       concrete Effects implementations; compose_host is the only one
backup.py        four assurance levels, because "backed up" is not "restorable"
recovery.py      PostgresRecoveryBundle.v1 - the role closure a dump omits
database_drift.py pure two-way descriptor/catalogue comparison; an independent
                 privilege audit universe is mandatory and table/column gaps
                 remain explicit until ProductDeploymentSpec can declare them
database_structure.py typed MODULE/PRODUCT catalogue sidecar and fail-closed
                 held-bytes verifier seam; v1 never treats the sidecar as a fact
drift.py         image + config + manifest digests vs the approved plan
transition.py    DB from/to contract, promotion_pending recovery and terminal
                 compare-and-swap receipt
conformance.py   the checks a product runs in its OWN CI
cli.py           dotmac-deploy
execution_plan_v3.py  successor plan document; digest remains ExecutionPlanDigestV1
authorization_v3.py  sole grant issuer from the fixed Control V2 pair provider
```

## Files

A dataset of `kind = "volume"` with a `[backup.datasets.files]` table (`volume`,
or `role_volume`, the code of a volume the roles mount, whose name
`backup-run` reads from the server's own file at every run: `<environment>_<code>`,
or the one under `[volumes]` in environment.toml;
`image`, `shrink_percent`, `storage_code`) is run, copied, cleaned up, rehearsed and watched
like a database, with the same `backup-run`, `backup-rehearse` and
`backup-health`. A run counts only when every file read from the volume is in
the packed copy unchanged. `backup-restore-files --into NEW` fills a volume it
makes and never writes into an existing one. After it, name NEW under `[volumes]`
and start the app again. While the running app doesn't use the volume that was
read, the run is held (`not-the-apps-volume`): health is red and nothing old is
removed. A dataset of
`kind = "object_store"` is refused. A deploy does not back up files: a migration
changes none.

A database run is always taken. It records, per storage code and counted after
the dump, the files and bytes the files module holds, and `backup-run`,
`backup-rehearse`, the deploy's backup step, `backup-health` and the restore's dry
run say it in the same words. Files that no run of ours holds hold the run
`files-outside:<n>`. No list of files is written and no command restores them:
the restored rows are the list.

To end that hold: declare the volume that holds the files (below) and give it a
good run (`storage_code` is the files module's code whose bytes it holds, such as
`local_disk`; the declaration belongs in the file the nightly run reads and in
the descriptor a deploy reads, and the volume is run once before the next
deploy. The volume dataset has the same code in both files. Without the line,
`validate` and `app init` say so, and `backup-health` reports `files-not-named`
once a run is held for files); or accept it, `backup-run --accept files-outside:<n>=reason`, which
lasts until one file more is recorded; or, outside production only, set
`outside_files_kept_by_provider = true` on the database dataset.

## A new installation

On an empty machine with a running PostgreSQL container and the environment's
files:

0. `sudo python3 engine.pyz app init --agent agent.pyz --engine engine.pyz
   --unit dotmac-deploy-agent.service --signer-key cosign.pub --execute`
   (Docker, cosign, the two programs and the agent's service);
1. `dotmac-deploy app init` (database, the four roles, keys into the values
   file; it names what only a person can give);
2. `dotmac-deploy app prepare`, then `app deploy`;
3. `dotmac-deploy app first-admin` (once: the organisation and its
   administrator, with `--assembly` naming the app's own, as
   `package.module:attr`; it prints the sign-in's one-time password link).

Settings start at their declared defaults and are changed in the app. Commands
are dry runs without `--execute`.

## Encrypted copies

The owner makes the keys and proves them. The app server holds public keys only.

1. On your own computer, not a server, install `age` and run `age-keygen -o main.key` and `age-keygen -o spare.key`; keep the two apart and never on an app server.
2. Each prints its public key (`age1...`); declare both: `offsite_recipients = ["age1...", "age1..."]`.
3. On a restore machine with Docker and `age`, bring one key file, `chmod 600` it, and set `<offsite setting>_RESTORE` to the restore login.
4. Run `dotmac-deploy -f backup.toml backup-rehearse --dataset <code> --environment <env> --from-offsite --identity-file <key> --execute --authorization order.json` (see Signed orders).
5. `restorable` proves that key opens the copy; remove the key file; do the same with the other key now and again before the proof is `offsite_proof_max_age_days` old (default 90).

Health asks for two proofs and neither covers the other: `local-proof`, a
`backup-rehearse` of a local run, which needs no opening key
(`restore_proof_max_age_days`, default 30; schedule it), and `offsite-proof`,
the exercise above.

**Copies are encrypted but not signed.** Someone with access to the second
server could put another file there, encrypted to your public key. The local
receipt (`<run>.offsite.json`) holds the checksum of every file that was sent,
so comparing shows it, unless the app server is lost as well. Nothing compares
them by itself, and a restore does not check them against the receipt.

The nightly run does not fail on a mistyped key: the local backup is taken and
only the copy is refused. `dotmac-deploy validate` refuses such a key in a full
deployment descriptor. A file holding only `[backup]` has no `validate`; its
`backup-run` without `--execute` reports the fault.

## Signed orders

`backup-run`, `backup-rehearse` and `backup-restore` execute only with
`--authorization order.json`, a file the owner signed, its signature beside it
as `order.json.sig`. A dry run needs none. This is not a Control Plane receipt.
**It prevents mistakes; it does not stop someone with root on the server.**

**Once, on your own computer:** `ssh-keygen -t ed25519 -f main` and the same
for `spare`, with a passphrase each. **Once, on each server,** as root, in
`/etc/dotmac/backup-order/` (folder and files owned by root, not writable by
others, no links), from each public key take only the type and the key:

```text
# allowed_signers
backup-order namespaces="dotmac-backup-order" ssh-ed25519 AAAA...main
backup-order namespaces="dotmac-backup-order" ssh-ed25519 AAAA...spare
```

`revoked_keys` must exist; it is empty, or one public key per line, again only
the type and the key: a line with anything more refuses every order. The server
needs `ssh-keygen` (OpenSSH 8.2 or later).

**Standing order,** for `backup-run` and `backup-rehearse`, until it runs out.
It covers the product and environment, whatever `backup.toml` declares:

```json
{"schema": "dotmac.backup-order/1", "order_id": "shop-2027", "kind": "standing",
 "product": "shop", "environment": "production",
 "not_before": "2027-01-01T00:00:00Z", "not_after": "2028-01-01T00:00:00Z"}
```

**Restore order,** for one day at most, one database server and named runs.
`backup-restore --list` (add `--from-offsite` when the source server is gone)
prints the runs and each target's identifier, and needs no order:

```json
{"schema": "dotmac.backup-order/1", "order_id": "shop-restore-1", "kind": "restore",
 "product": "shop", "environment": "production",
 "not_before": "2027-03-01T08:00:00Z", "not_after": "2027-03-02T08:00:00Z",
 "server": "7301234567890123456",
 "runs": {"primary": "primary_20270301T010000Z"}}
```

**Sign:** `ssh-keygen -Y sign -f main -n dotmac-backup-order order.json`, then
copy `order.json` and `order.json.sig` to the server.

- A restore order is used up by one successful restore, also when only some of
  its datasets were chosen with `--dataset`, and also when the stored secrets
  could not be recovered. The record is in `/var/lib/dotmac/backup-order/spent/`,
  so a restore runs as root.
- A restore that stops halfway removes nothing. Remove by hand the databases it
  made (they are the ones that were not there before; a half-loaded MongoDB
  needs a new server), use a new `--secrets-dir` if passwords had been written,
  and run again within the day.
- A rebuilt server has a new identifier and needs a new order. Servers cloned
  from one image share an identifier, so an order for one fits the other.
- The server a backup came from is always refused.
- Health reports `dotmac_backup_order_days_left` and alarms from 30 days. A
  missing or forged order shows as a late backup. Update the receiver on the
  second server too, or the days are not passed on and its `prune` removes as
  before.
- A standing order names no server: it holds on any server of the product and
  environment. After a server is replaced, the clean-up is held back only where
  earlier runs of the old one are there to compare with (`server-changed`).
- Space: `backup-health` warns while `--warn-nights` (default 7) good nights are
  left, counting every dataset as sharing the disk and the second place's room.
  Each problem is its own figure, `dotmac_backup_problem{problem="..."}`, with
  its own alarm. A run dated after an order's end counts as the end passed, also
  when the clock was turned back since.
- A run dated far ahead therefore stops every clean-up, here and at the second
  place, for good. Health names it: `run-dated-ahead:<run>`. Check it: compare
  `created_at_epoch` in `<run>.dmbackup.json` with the server's clock, the
  file times and `<run>.log`, and with the runs before and after. What to do:
  first set the clock right (a clock turned back makes good runs look ahead: then
  nothing is moved). If the run's date is wrong, the owner decides; by hand, move
  every file whose name starts with that run's name out of the dataset's folder,
  here and at the second place, and keep them. Nothing is removed automatically.
- When a standing order that is otherwise good has run out, the nightly
  `backup-run` still captures and copies, and nothing old is removed on either
  side. Health reports `order-ended` until a new order is signed, and the
  clean-up then goes on by itself. Practice runs and restores refuse, and so
  does everything when the order is missing, forged, revoked or unreadable.
- A restore that could not say whether all its data went in (it was killed in
  the last load, or the record could not be written) leaves the order in doubt,
  and it is not used again.

### Restoring on a new machine

Bring all of these; a signing key alone is not enough:

1. the order and its signature, `allowed_signers` and `revoked_keys`;
2. one `age` key file (`chmod 600`);
3. the restore login, in `<offsite setting>_RESTORE`;
4. `backup.toml`;
5. the app key files (`--key-dir`) and the app image (`--app-image`), where the
   app encrypts with keys of its own. With `dotmac-app-key` that is at least
   `worker/worker.keys`. Without the key files the restore refuses
   before any change and the order is kept. To take the data alone, knowingly,
   add `--data-only`: stored passwords and keys cannot be recovered, the command
   ends with an error that says so, the order is used up and the record says
   `data_only`;
6. Docker with the new, empty database server, `ssh-keygen`, `age` and the SSH
   client.

#### The rehearsal on an empty machine, by hand

A Lima virtual machine on the owner's Mac, once before this version goes live,
with PostgreSQL and the second place. Replace the words in capitals. **Not yet
followed: correct this list while doing it.**

On the Mac:

```bash
brew install lima
limactl start --name=restore --tty=false template://ubuntu-24.04
limactl copy dotmac_deployment_foundation-VERSION-py3-none-any.whl \
  backup.toml main.key RESTORE_SSH_KEY restore:/tmp/
ssh-keygen -y -f main | cut -d' ' -f1,2    # and the same for spare
limactl shell restore
```

In the machine, as root (`sudo -i`):

```bash
apt-get update && apt-get install -y docker.io age openssh-client python3-venv
python3 -m venv /opt/deploy
/opt/deploy/bin/pip install /tmp/dotmac_deployment_foundation-*.whl
mkdir -p /root/restore /etc/dotmac/backup-order
cp /tmp/backup.toml /tmp/main.key /tmp/RESTORE_SSH_KEY /root/restore/
chmod 600 /root/restore/main.key /root/restore/RESTORE_SSH_KEY
cd /root/restore
printf 'backup-order namespaces="dotmac-backup-order" %s\n' \
  "MAIN_PUBLIC_KEY" "SPARE_PUBLIC_KEY" > /etc/dotmac/backup-order/allowed_signers
touch /etc/dotmac/backup-order/revoked_keys
chmod 755 /etc/dotmac/backup-order && chmod 644 /etc/dotmac/backup-order/*
export OFFSITE_SETTING_RESTORE="/usr/bin/ssh -i /root/restore/RESTORE_SSH_KEY USER@SECOND_SERVER"
ssh -i /root/restore/RESTORE_SSH_KEY USER@SECOND_SERVER true  # accept its host key once
docker run -d --name CONTAINER -e POSTGRES_PASSWORD="$(head -c 24 /dev/urandom | base64)" postgres:MAJOR
/opt/deploy/bin/dotmac-deploy -f backup.toml backup-restore --environment ENVIRONMENT \
  --list --from-offsite --secrets-dir /root/restore/secrets
```

`CONTAINER` is the `container` of the dataset in `backup.toml`, `MAJOR` the
PostgreSQL version of the source. `--list` prints the runs and the new server's
identifier. On the Mac, write `order.json` with them (above), sign it, and
`limactl copy order.json order.json.sig restore:/tmp/`. In the machine:

```bash
cp /tmp/order.json /tmp/order.json.sig /root/restore/
/opt/deploy/bin/dotmac-deploy -f backup.toml backup-restore --environment ENVIRONMENT \
  --from-offsite --identity-file /root/restore/main.key \
  --secrets-dir /root/restore/secrets --authorization order.json --execute
```

Where the app has keys of its own, add `--app-image IMAGE --key-dir FOLDER`
with the key files copied in. Check the data, then destroy the machine, which
holds a key and restored data: `limactl delete --force restore` (on the Mac).

## Status

Built and validated in this repository. **Not published, not installed from an
index, and not pinned by any product** — `AGENTS.md` rule 30: a repository-local
fact is not a release claim, and a release lane that exists is not a
publication.

Its test suites RUN: Observer, commit `484d3ac6`, `tests/unit tests/architecture`
exit 0 with zero failures and 12/12 quality targets passing. Tests are not run
on a workstation.

What has NOT run is the disposable-host rehearsal
(`scripts/deployment_rehearsal.sh`) — a real engine, a real database, a real
handoff and a real rollback. Because this package executes migrations, backup,
handoff and rollback, that rehearsal gates the FIRST PUBLICATION, not merely
production adoption. See `docs/inventories/deployment-foundation-rehearsal.md`.

## Source-only immutable startup observations

`ProductDeploymentSpec.v5` adds required `startup_config` references. Versions
v1–v4 reject that section and keep their canonical projection. V5 inherits v4
candidate material probes separately; those probes remain candidate readiness.

```toml
[startup_config]
schema = "StartupConfig.v1"
complete = true
binding = "process_start"

[[startup_config.roles]]
role = "web"
environment_names = ["APP_MODE"]
material_names = ["INTEGRATION_CREDENTIAL"]

[[startup_config.roles.mounts]]
mount_index = 0
classification = "nonsecret_file"
```

Each sorted role declaration covers exactly the existing environment/material
names and every placement mount by index. It repeats no values. The first
profile requires exactly one replica per declared role, literal nonsecret
environment values, no role volumes, and read-only repository regular-file or
`host_material` custody mounts. Named/data volumes and overlapping targets on
observed roles refuse. Repository paths are confined and walked without
following symlinks. `custody_file` references go to custody; Foundation does
not resolve their material paths or read their bytes.

An embedder explicitly installs `startup_assignment_custody` on `Executor`.
There is no accepting default or new public postexecution authorization path.
V5 checks the provider and custody capability before dispatch consumption.
Only the actual successful consuming deploy path mints a private continuation,
which remains tied to that Executor/run and original held deployment lock.
After steps, stability, product postflight and exposure reconciliation, the
Executor collects every role and rechecks the pinned instances and authority
before publishing `DeploymentOutcome.live_instance_observations`. Any startup
failure returns a bounded `VERIFY_ROLES` failure with `FAILED` standing and
preserves the mutation record; no partial observations publish. Cleanup only
releases observation handles and clears the continuation; the caller releases
the deployment lock. Historical deployment-evidence serialization is unchanged.

The observer selects one full container ID once, then inspects that ID only.
Docker emits narrow structural facts and environment slot/comparison outcomes;
actual environment values and material-value hashes never enter evidence.
The approved exact image reference is checked independently of alias order.
Actual readonly repository mounts and files must match the approved paths and
digests; descriptor-approved environment digests are emitted only after equality.

`StartupAssignmentCustody.confirm_startup_assignment` must independently attest
assignment **at process start**, its immutability since then, and the exact
instance/start/material/custody-reference roster. For custody mounts this also
requires independently inspecting their actual source/target assignment and
readonly regular-file profile for the pinned instance. Current files alone do
not prove historical assignment. Foundation checks bounded immutable
installation/config/credential identities and roster equality; Control later
compares those identities with its immutable enrollment and committed dispatch.
A well-formed identity returned by custody is not proof that it matches Control's
expected installation or credential version. These DTOs are not authenticated
or signed attestations. No production custody provider or accepting enrollment
join is qualified by this source change. Releases and operational changes remain
paused.

The Compose observer additionally requires a Linux Docker host and permission
to read `/proc/<pinned container PID>/root` from the controller process. It walks
only declared literal nonsecret targets inside that namespace with nofollow
components, compares source/target file identities and approved bytes, and
rechecks the same full container ID/PID/start/restart. This detects stale bind
inodes after host pathname replacement. It executes no command inside the
container. Rootless, remote-daemon, inaccessible namespace, symlinked target,
and other unsupported layouts refuse. `startup_proc_root` is fixed host-provider
composition (the `/proc` default; explicit synthetic roots are for tests), not
request material or a configurable observation target.
