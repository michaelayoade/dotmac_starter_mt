# dotmac-deploy-agent

Runs on a server. Asks the control plane for signed orders, checks each one,
runs the deploy engine and reports. Outbound HTTPS only; stdlib and
`cryptography` only.

## What it checks before doing anything

Signature (the order keys in the root-owned `server.toml`), this server, an order
number not more than a day ahead of the clock and higher than the last one of
that key, not expired, an allowed environment. The engine checks the expected
running image, the prepare, the image's commit label and build signature, and
which values the image declares.

Every order gets an answer: a refusal with a code, or the finish report. The same
order delivered again is answered with where it stands and is not run again.

## What an order can ask

The fields and reports are those of [the order format](ORDER-FORMAT.md), `v1`. `report` and
`update_agent` are the agent's own; the rest go to the engine. No command or path
travels in an order, and tool output stays on the server.

An agent image is signed like an app for the ordered commit, carries
`/dotmac/agent/agent.pyz` and the label `io.dotmac.agent.build`, the same number
as `BUILD` in the source. An order never installs a lower number or a replaced
agent; `dotmac-server agent-go-back` does.

## The engine

    <engine> app status --env E --server F      the engine's recorded state
    <engine> app carry-out --env E --server F   {"operation", "fields"} on stdin

`carry-out` prints `{"step", "state"}` lines and then `{"finish": report}`. It
runs apart from the agent (`runner`: `systemd` gives each run a unit of its own,
`process` a session of its own), so stopping the agent does not cut it off. One
app has one order at a time. Another app's order is held, reported as the step
`waiting_for.<environment>`, and follows as soon as no run is alive; if its 15
minutes pass first it ends `failed_unchanged`. An agent update waits until no
engine run is alive.

The unit of a run is protected like a service (`run.PROTECTIONS`). Not protected:
the Docker socket, which is root on the host, and `/etc`, where the proxy route
and Nginx live.

To stop a deploy, on the server:

    systemctl stop dotmac-deploy-agent 'dotmac-order-*'
    dotmac-server resume <environment> --execute

Stop the agent too, or it resumes the run. `resume` goes back if the database was
not touched yet, and otherwise finishes; it cannot undo a migration.

## Wire formats

- Order: `{"payload": b64, "signature": b64}`; Ed25519 over
  `dotmac.deployment-order/v1\n` + payload bytes.
- Requests carry `X-Dotmac-Server`, `X-Dotmac-Time`, `X-Dotmac-Signature`:
  Ed25519 over `dotmac.agent-request/v1\n` + method, path, time and body SHA-256,
  joined by newlines.
- `POST /agent/v1/enrol` `{code, public_key, agent_version}` ->
  `{server_id, order_keys}`; `/agent/v1/poll` takes the contact report and
  answers `{orders}`; `/agent/v1/reports/step` and `/agent/v1/reports/finish`
  take those reports. 400, 409 and 422 set a report aside; anything else keeps it.
- Order key fingerprint: `sha256:` and the SHA-256 of the raw public key, in
  full. The control plane's screen shows it inside the command to type.

## On the server

    dotmac-server enroll <url> <code> --key sha256:<64 hex> --execute
    dotmac-server enroll <url> <code> --key sha256:<64 hex> --again --execute
    dotmac-server allow <environment> <folder> --execute
    dotmac-server adopt <environment> <image@sha256:...> --execute
    dotmac-server status
    dotmac-server go-back <environment> --execute
    dotmac-server deploy <environment> <digest> --execute
    dotmac-server try-again | restore | resume <environment> --execute
    dotmac-server close <environment> --execute
    dotmac-server agent-go-back --execute
    dotmac-server trust <order key> --execute

`resume` finishes, or goes back from, what was cut off. `close` gives up on an
open order whose run has ended.

Without `--execute` a command only says what it would do.

## Install

On Ubuntu 24.04, `dotmac-deploy app init` (with `--unit
deploy/dotmac-deploy-agent.service`) installs Docker, cosign, the engine
and the agent from two files built from the source; it is a dry run without
`--execute` and takes no secret. Build them with `python -m zipapp
packages/dotmac-deploy-agent/src -m dotmac_deploy_agent.cli:main -o agent.pyz`,
and the same for the engine's `src` with
`dotmac_deployment_foundation.cli:main`. Then, as root on the server,
`docker --config /etc/dotmac-deploy/docker login <registry>`: the agent's unit
hides the home folders, so a login under `/root` is not seen and an agent update
is refused as `signature`. An update switches `releases/current`; with no contact
in five minutes the launcher switches back.

`practice/` holds the Lima practice server: `build.py` (keys, registry, sample
images), `control_plane.py` (a stand-in control plane running the real module),
`tunnel.sh`, `fence.sh` and `guest_app.py`.
