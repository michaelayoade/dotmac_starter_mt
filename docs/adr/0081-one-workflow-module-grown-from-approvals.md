# ADR-0081: One workflow module, grown from approvals

- Status: Proposed (draft; the direction was confirmed by Michael, 2026-12-22)
- Date: 2026-12-22
- Decider: Michael
- Related: ADR-0026 (approvals decide approval, never the transition; amended
  here), ADR-0040 (narrow independent owners; its Workflow Runtime row is
  amended here), ADR-0024 § 14 (not used for joining code), ADR-0006, ADR-0008

## Context

An organisation needs to set up its own approvals and everyday management
processes. ADR-0026 gave approvals a narrow owner and rejected a workflow
module around it; ADR-0040 kept a separate Workflow Runtime that stores run
progress but knows nothing about who approves, and nothing uses it. A separate
definitions module over both would save a vote on one side of a module boundary
and move the step on the other.

## Decision

1. **One module.** `dotmac-approvals` grows into the workflow module. Its code,
   schema and lineage stay `approvals`; released histories are not renamed. What
   staff see is a label.
2. **Two step kinds: approval and task.** A third needs a real process that
   cannot work without it. No scripts, webhooks, AI actions or "when X do Y"
   rules.
3. **Who owns what.** The business module says what can be asked, the admin says
   who and when, and the business module does the act. ADR-0026's "decides,
   never performs" is unchanged: a finished run yields a clearance.
4. **The joining code lives in the assembly.** It is not an ADR-0024 § 14
   composition package: § 14 names two such packages and allows one per
   deployment, and this decision does not amend it. For one business module the
   assembly holds the `ProcessDeclaration`, implements the people port, submits
   items, and takes the clearance and calls the owner's command in one
   transaction. It uses only the module's top-level `__all__`. The declaration
   type moves to the kernel once two processes use it.
   **Lock order: the run first, then the owner's record**, on every path,
   including editing an item and cancelling its run.
5. **Approval is on by default for every process**, and only an admin turns it
   off: a module may suggest other settings, never approval off, and a declared
   default definition has an approval step on every path. Off means off: approval
   steps are skipped. While approval is on, every path needs an approval step or
   the admin's explicit mark "no approval needed"; a path that merely lacks a
   step is refused at publish. **Own approval is off by default**; when allowed,
   a reason is required and the vote is marked. **One person may approve two
   steps of one item** unless the process says otherwise; the different-person
   setting counts the person voting and the person voted for. Settings need a
   permission and are audited. Items keep the settings and the definition version
   they started with.
6. **An approval request names a policy revision or a process definition, never
   both.** Votes stay in one table, which the online roles may only append to.
7. **Delegation is a record** (from, to, from date, to date) checked and locked
   at the vote. Only the holder, or an admin with the delegation permission, may
   record it, never in their own favour. A delegate cannot approve their own
   item, vote twice or pass it on. The control plane holds no records, so it
   refuses every delegated vote.
8. Second-person checks in other modules are not changed by this decision.
9. **Time.** Exact moments are stored in UTC. Due dates set in days, delegation
   days and "overdue" use the calendar date in the organisation's
   `display.timezone` (UTC when unset).

## Two approval paths

New tenant work uses **processes**. The policy-revision request API remains for
existing callers and the control plane. Process approvals record no MFA
(`mfa_verified` is always false) and have no per-level "different person" rule,
only the per-process setting above. A process that needs MFA must not use this
path yet.

An approval that has not been acted on blocks a new run of the same item until
it is cancelled. After an act, the owner's own state check must refuse a second.

## Amendment to decision 4 (2026-12-22): the business module joins itself

ADR-0024 § 16 lets a module use the modules below it by name, so the joining
code no longer lives in the assembly. The business module declares its
`ProcessDeclaration` (the type stays here), submits its items, checks its own
rules at every vote and performs its own act in the same transaction. The
assembly supplies the people port and the organisation's settings. Expenses is
the first. The lock order is unchanged: the run, then the owner's record.

A declaration may also name `chosen_people`, people a submission picks (an
expense claim's approver), which a step may then ask for.

## Amendment: authority limits (2026-12-22)

A process may declare one amount fact as limited. An organisation then limits
what a person or a role may approve of it, per item and per calendar period
(day, week from Monday, month, quarter, year). Every approving vote is checked
with the limit rows locked. A person's own limit replaces their roles';
otherwise the highest role limit applies; none set means none applies. A
delegate's vote is checked and counted against the delegator. The control plane
has no processes and no limits.

A step may ask for the **manager with authority**: the first manager above the
submitter (or `line_manager_of`) who holds the act permission, is not one of the
item's own people while own approval is off, and is within their limits when the
item is submitted. It is one person, not a chain of approvals. With no such
manager the submission is refused. With no limits set it is the first eligible
manager.

This widens the § 7a amendment below in one respect: a period limit needs a
total, so `authority.py`, and only it, **adds** amounts of one currency. There is
still no conversion, rate, rounding, multiplication or ledger logic, and the
guard's companion test shows it fires for each. Queries for limits live in
`limits.py`, added to the module's service layer.

## Amendments

- ADR-0026: the rejection of a workflow module around approvals is withdrawn to
  the extent of decisions 1-6.
- ADR-0040: the "Workflow Runtime: retain as `dotmac-workflow-runtime`" row is
  superseded; see retirement below.

## Amendment to ADR-0026 § 7a: amount limits (2026-12-22)

§ 7a kept money, currency and FX out of approvals and left threshold routing to
the domain. An organisation's admin now sets conditions such as "over NGN
100,000 takes a different path" (confirmed by Michael, 2026-12-22). § 7a is
amended, narrowly:

- The business module supplies the amount as the kernel's typed `Money`, which
  carries its currency.
- Each condition names its own currency. A submission in a different currency
  is refused with an error naming both. One fact's limits in one definition use
  one currency. A change of company currency therefore needs a new version.
- This module only compares. No conversion, rates, rounding of supplied
  amounts, arithmetic or ledger logic.
- The policy-based request API is unchanged and still receives an already
  resolved policy.

`test_the_module_holds_no_money_currency_or_fx_vocabulary` is narrowed to
match: only `conditions.py` may import `Money` and `Currency` and name them, it
may not call conversion or arithmetic, and a companion test shows the guard
still fires outside that.

## For the reviewer: a guard was widened

`test_query_construction_lives_only_in_the_service_layer` allowed queries in
`service.py` only. It now lists three files explicitly: `service.py`,
`processes.py` and `delegations.py`. The no-commit, no-rollback check was
extended to the same three. Consumers still may not query `mod_approvals`.

## Retiring `dotmac-workflow-runtime`

Not done here. It needs, in one reviewed change:

- confirmation that no product composes it or holds rows in `mod_workflow`
  (its dossier lists no contract consumer);
- removal of the package, its path dependency in `pyproject.toml` and
  `poetry.lock`, and its release entries in `.github/release-modules.json`,
  `release-module.yml` and `recover-module-release.yml`;
- its ledger row in `dotmac_kernel.namespaces` KEPT: allocations are permanent;
- updates to the architecture tests and baselines that enumerate it (module,
  released-migration, composition boot, kernel version sync, conflict-savepoint
  backlog, parity sources) and to `ARCHITECTURE.md`, `MODULE_CATALOG.md`,
  `docs/modules/work.md` and the parity dispositions.

Published versions and tags stay.

## Consequences

- The approvals wheel gains tenant tables and needs `tenant_audit_log.v1` from
  an assembly that selects the tenant plane.
- The module grows wider; the two-step-kind limit is the guard.
- Process notices and reminders wait for event delivery; automatic retry of the
  act waits for the background task module.

## Rolling back the schema

Downgrade refuses once delegations, own-approval votes or runs exist. Where it is
allowed (below `ap_0005`), Alembic can leave the `tenant_audit_log.v1` provider
revision recorded beside a kernel head that already implies it, and the next
upgrade then refuses with "overlaps". Only after that refusal, run:

    DELETE FROM public.alembic_version WHERE version_num = '0029_audit_history_shape';

The revision named is the assembly's binding for that prerequisite. Do not use
`alembic stamp --purge`: it clears every row.

## Control Plane, before it takes this release

Nothing in the Control Plane is changed here. In one change with its pin:

- move the kernel to `>=0.1.0a113` (the package floor; CP pins a100). The vote
  repair does not reach CP without that move and the new approvals pin;
- add a reason to the decision route, `RecordDecisionCommand` and the adapter
  and pass it as `comment`: without it, a self-approval that a live policy allows
  is refused;
- add a vendor revision that depends on `ap_0005_delegations` and revokes
  UPDATE and DELETE on `platform_approval_decisions` and DELETE on
  `platform_approval_requests` from `platform_api`. `v013` grants the former and
  is unordered against `ap_0005`; its grant verification must be allowed for too.
