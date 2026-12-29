# dotmac-deployment-control

What should run where, and what happened. Platform plane only (`mod_deploy`).

This repository is the one source (owner decision, 22 December 2026).

## Records

- **Environment** (`deployment_targets`): an app, somewhere, its values and its server.
- **Server**: a machine running the deploy agent, and the agent's public key.
- **Deployment**: one numbered order and how it ended.
- **Step**: what the server reported, append-only.

## Rules the database holds

- One active (`ordered` or `running`) deployment per environment.
- A server's order numbers only rise; a number is used once.
- What an order says cannot be changed; what is written when it starts and ends
  is written once; an ended order stays ended; a server's key is final; nothing
  in the history is deleted.

## Using it

Commands take a `Session` and never commit. A person presses: `propose_deployment`
(report, prepare, deploy, back_up, rehearse_backup), `try_again`, `go_back`,
`restore`, `confirm_deployment` or `update_agent` (of a server, alone), then
`start_deployment`. `abandon_deployment` gives up on a running order.
A server's messages go to `report_step`, `finish_deployment` and
`record_server_contact`, after the assembly has verified their signature and
passes the proven `server_id`; an order is named by that server and its number.
`pending_orders` returns `DeploymentOrderV1` documents for the assembly to sign.
`expire_overdue` is for a worker.

The actions in `SECOND_STEP_ACTIONS` are refused unless the command says
`second_step_done=True`; the assembly proves the step before saying so.

The module calls nothing outward and holds no private key. It serves the screens
and the deploy agent's routes; the composing app supplies versions, the second
sign-in step, the order seal, the request check and the front-door secret with
`install_deploy_host`.

## Not yet

Screens that change anything, order signing and server enrolment codes are later
slices. The tables written by 0.1.0a17 and earlier are no
longer written; `dc_0018` will drop them after their rows are exported.
