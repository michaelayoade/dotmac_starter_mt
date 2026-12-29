# ADR-0024: Applications compose by synchronizing data

**Status:** Accepted. Amended 2026-08-13 (§ 6, the Integrator is the sole
external connector control plane), 2026-08-19 (Context, caller-owned runtime),
2026-08-24 (§§ 8–9 below, outbound provider neutrality and connector
completeness) and 2026-08-24 again (§§ 10–12 below, the correction: the
canonical schema belongs to the domain contract, a published version is
succeeded rather than redefined, and a capability exposes product meaning
rather than provider workflow), and 2026-08-26 (§ 13 below, caller-path parity:
an independently released caller binds to a pinned published contract, with a
non-vacuous binding), and 2026-11-03 (§ 14 below, a bounded exception to § 2
for two named composition packages; approved by Michael), and 2026-11-18
(§ 15 below, one Integrator deployment per application; approved by Michael
as decisions D1-D13 of the topology options paper), and 2026-12-07 (§ 14.6
S15 posting package withdrawn; accepted on merge, approved by Michael). Every amendment
is a dated addition; no earlier text is rewritten, and where a later section
supersedes an earlier framing it says so by name.
**Date:** 2026-08-13
**Decision owner:** Michael
**Scope:** FLEET-WIDE. Applies to every Dotmac application and installable
module.
**Relates to:** ADR-0006 (independently released modules), ADR-0008
(declaration registries), ADR-0010 (thin adapters), ADR-0014 (idempotency),
ADR-0017 (adoption is the scarce resource), ADR-0021 (independent application
planes), ADR-0023 (dual-plane module persistence), ADR-0061 (a payout is ERP's
decision and its provider is a binding), ADR-0062 (modules own metric
definitions; assemblies own exporters)

## Context

Dotmac applications need to exchange customer, subscriber, ticket, work-order,
commercial and operational facts. That does not make them one application and
does not transfer ownership of those facts. A direct database read, a shared
model import, or an importer that assigns another application's status makes
the receiver depend on the sender's deployment and creates a second decision
path.

Installable modules have a different composition boundary. A product installs
a pinned module into its own assembly and database. The module may therefore
own tables in that installation, but it must remain independently releasable:
it cannot import the product or a sibling module, and two applications never
share one installation's module rows.

The failure mode is the same in both cases: a convenient integration silently
becomes authority. The result cannot be repaired reliably because nobody can
say which writer wins.

**Decision amendment — 2026-08-19 (caller-owned runtime).** A reusable kernel
service that accepts an application's SQLAlchemy `Session` must use only that
session and must not import an eager kernel engine/session owner as a side
effect of an operation. Otherwise an independently assembled adopter gets two
database runtimes even though the service's typed contract appears
caller-owned. Shared transaction mechanics may be private, import-safe helpers
that operate on the supplied session, but they construct no session, own no
boundary, and never commit or roll back the outer transaction. The canonical
public transaction authority remains `dotmac_kernel.db`; moving its pure
SAVEPOINT implementation behind such a helper is not a second authority.

## Decision

### 1. Every application is an independent authority boundary

Each application owns its repository, runtime, database, migrations, sessions,
authorization and domain decisions. Cross-application integration uses
versioned APIs and webhooks to synchronize data. It never uses:

- another application's database connection, schema, table, ORM model or
  filesystem;
- a foreign key into another application's database;
- a shared session, cookie or request guard; or
- an imported mirror as the only copy of an authoritative fact.

An external identifier is provenance, not authority and not a substitute for a
local key.

### 2. Every module is independently releasable and locally installed

An installable module owns one package, manifest, namespace and migration
lineage. It may depend only on its declared base surfaces, such as the kernel or
published UI package. It never imports the consuming assembly or another
business module.

The consuming assembly is the composition root. It pins the module, composes
its lineage, supplies product declarations, and owns any relation between the
module and product data. A second application installs its own copy and owns
its own rows. Sharing module code does not mean sharing module persistence.

When two modules need coordination, the assembly connects their published
contracts or records an event/command. Neither module reaches into the other's
implementation.

### 3. Synchronization carries observations; the local owner makes decisions

An Integrator connector authenticates provider ingress, deduplicates it, and
maps the provider-specific payload into a versioned, provider-neutral
capability message. The receiving product authenticates the Integrator,
validates that typed message and records the local observation. The observation
records at least the source declaration, external identity, observed version or
fingerprint, and observation time.

A resolver or reconciler then does one of two explicit things:

1. updates a rebuildable local projection of a remotely owned resource; or
2. submits a command to the local owning service, which applies its own policy
   and lifecycle guards.

The importer does not assign an authoritative status, permission, entitlement
or lifecycle field directly. An illegal or conflicting remote transition is a
visible reconciliation result, not a silent overwrite.

If an observed remote request creates work for the receiver, the receiver may
create a new locally owned record with a provenance link. From that point its
lifecycle is local; synchronizing the two records does not make either
application a writer of the other's state.

Outbound delivery occurs after the local transaction through an outbox or an
equivalent durable delivery seam. A local decision transaction never waits on
another application.

### 4. Shared behavior contains no product or provider switch

Shared module and kernel execution paths do not branch on product names,
provider names, plan names, deployment modes, nullable-scope shortcuts, or
boolean switches such as `is_sub`, `is_erp` or `platform=`. Architecture and
adoption evidence may of course name the real products it proves.

Products declare only provider-neutral domain ports and accepted capability
contract versions. Provider identities, capabilities, endpoints, secret
references and wire mappings are connector-plugin declarations inside the
Integrator. Adding a provider installs a plugin and binding; it does not edit a
product, module, kernel or Integrator-core conditional tree. Secret values are
materialized only through the Integrator's approved secret seam.

Configuration does not choose business authority. The owning system is named
in an accepted contract or ADR; configuration only selects how an authorized
adapter reaches it.

### 5. Ticket ownership follows the local workflow, not the word “ticket”

`dotmac-ticketing` is installed independently in each adopter. The shared
package owns the product-neutral lifecycle mechanism; it does not create a
fleet-wide ticket database.

- Sub owns operational customer, subscriber and service tickets.
- ERP may own internal back-office, project and employee-support tickets.
- The vendor control plane owns vendor-support tickets about accounts,
  deployments and licences.
- A ticket owned by another application does not become a ticket row in the
  receiver merely for display or foreign-key compatibility. If it creates
  legitimate local work, the receiver creates a separately owned ticket with
  an opaque Integrator correlation reference. Otherwise its receipt and
  transport evidence remain in the Integrator.

Any transfer of one of those ownership boundaries needs an accepted ADR with a
shadow, cutover, repair and legacy-writer retirement plan.

### 6. The Integrator is the sole external connector control plane

**Decision amendment — 2026-08-13.** Every Dotmac product retires direct
provider clients, provider credentials, provider webhook verification,
connector scheduling, checkpoints and delivery retries from its application
runtime. Those responsibilities belong to the independently deployed Dotmac
Integrator. Product applications expose versioned, capability-specific domain
ports and receive typed, authenticated observations or commands from that
runtime; they do not know which provider implementation produced them.

"Independently deployed" is a runtime boundary, not a code-location exception
to Starter's layering. The Integrator has two first-party artifacts:

- `dotmac-integration` is the independently versioned, stateful Starter module.
  It owns the reusable registry, connector definitions and installations,
  immutable configuration revisions, capability bindings, secret references,
  ingress receipts, outbound delivery, retries, checkpoints, run/record
  outcomes, repair evidence, and its own `mod_*` schema and migration lineage.
- `dotmac_integrator` is a thin assembly repository and deployment. It pins
  `dotmac-kernel`, the exact `dotmac-integration` release and connector plugin
  distributions, composes them, and supplies deployment configuration. It does
  not implement a second registry, retry engine or persistence model.

Products do not each compose `dotmac-integration`; doing so would duplicate
credential ownership, provider-account rate limiting, backoff and idempotency.
The thin Integrator assembly is the module's authoritative runtime and products
reach it over their provider-neutral ports. Neither artifact owns product
business state, imports a product ORM model or writes a product database. A
product domain owner remains the only writer of local decisions.

`dotmac-integration-client` is reusable HTTP transport policy—retry,
idempotency, request correlation and circuit breaking. It is not the control
plane, connector registry, configuration store or a second domain owner. The
production-used integration platform in `dotmac_sub` is the mandatory
product-first source for the `dotmac-integration` module extraction; provider
branches are removed from the source products as each capability cuts over.

A receiving product stores a remote projection only when a named local reader
needs remote state and a named reconciler can rebuild it. Foreign-key
convenience, dropdown display and migration inertia are not sufficient. When
only correlation is needed, the product stores an opaque Integrator reference
on its own record and the external payload/timeline remains outside its
operational domain schema.

### 7. External systems integrate through a reusable connector-plugin SPI

The `dotmac-integration` module supplies a single versioned SPI and generic
package-metadata discovery; the `dotmac_integrator` runtime loads independently
released connector distributions through it. The module core and thin assembly
contain no fixed provider enum, import list or `if provider == ...` branch. A
connector distribution registers itself through package metadata and publishes
a manifest containing:

- a stable connector code and SPI version range;
- the capability contract versions it implements, such as
  `ticket.observation.v1` or `inventory.availability.v1`;
- a JSON-schema configuration contract containing secret REFERENCES, never
  secret values;
- its supported ingress, polling and delivery modes; and
- factory entry points for only those declared capability handlers.

The `dotmac-integration` module owns the generic plugin registry,
installation/configuration revisions, capability bindings, secret
materialization boundary, inbox/outbox, idempotency, retries, checkpoints,
health, audit evidence and repair commands.
Each `(installation, capability)` has exactly one active connector binding;
duplicate ownership or an incompatible SPI/capability version refuses startup
or activation. Connector plugins translate provider wire formats and perform
provider I/O. They do not import product code, open product databases, make
business decisions, persist a second delivery ledger, or implement their own
retry/checkpoint engine.

Products publish provider-neutral capability ports. Adding or replacing an
external system therefore installs/configures a connector plugin and binds its
capabilities; it does not release ERP, Sub, the kernel, or a business module.
Connector plugins may be deployed in isolated workers, but their registration,
configuration and delivery evidence remain in the one Integrator module
installation composed by `dotmac_integrator`. `dotmac-integration-client` may
implement reusable HTTP transport inside that SPI; it does not become the
plugin registry or orchestration owner.

This decision concerns external **application/data integration**. A typed
resource driver used locally by one owning application—such as an object-store
`StorageProvider` beneath `dotmac-files`—is not thereby an Integrator connector.
It remains behind its owning module's published seam, carries no product-domain
payload or cross-application authority, and is still forbidden from appearing
as a hardcoded conditional in shared execution paths.

## Decision amendment — 2026-08-24 (outbound: what a provider branch actually is, and what a complete connector ecosystem means)

The nine outbound commits (kernel machine credentials through the Flutterwave
v4 and Remita command legs) turned §§ 4, 6 and 7 from a receiving-side rule
into a two-way one: products now *send* through the Integrator, not only
receive from it. Two things that were adequate as principles stopped being
adequate as review instructions. This amendment states both concretely. It adds
nothing to §§ 1–7 and contradicts nothing in them.

Two rulings needed their own records rather than a paragraph here:
[ADR-0061](0061-a-payout-is-erps-decision-and-its-provider-is-a-binding.md)
(who decides a payout, and that `payments.payout.v1` is one contract with
interchangeable bindings behind it) and
[ADR-0062](0062-modules-own-metric-definitions-assemblies-own-exporters.md)
(a module declares metric names; the deployed assembly exports them). Both
extend this decision; neither replaces any part of it.

### 8. A capability contract is one contract, and a provider branch is one of six concrete things

**8.1 One capability, one contract, one payload.** A capability id such as
`payments.payout.v1` or `messaging.send.v1` names a business act, not a
provider's endpoint. There is exactly one of each in the fleet. Forbidden: a
provider-named id (`payments.payout.paystack.v1`); a provider-shaped sibling id
meaning the same act in another provider's vocabulary
(`payments.transfer.v1`); and a per-connector command payload dialect behind a
shared id — which is the same violation with the branch pushed into whichever
product has to build the payload. A `vN` bump records a change in what the
product means, never a change in what a provider exposes.

**8.2 What "products contain no provider branch, credential or client" forbids,
concretely.** § 4 said this as a principle and a reviewer still had to
interpret it. In a product repository — ERP, Sub, Academy, the vendor control
plane — each of the following is a defect, by name:

| Forbidden in a product | Lives instead in |
|---|---|
| `if provider == "paystack"`, `match provider:`, a `Provider` enum, or a provider-keyed dict of behaviours | the connector distribution; selection is a capability binding in the Integrator |
| importing a provider SDK, or writing a provider HTTP client (`paystack`, `flutterwave`, `remita`, `mono`, a Meta Graph call) | the connector distribution, the only artifact that performs provider I/O |
| a provider API key, webhook signing secret or OAuth credential in product config, env, settings rows, or a secret path the product dereferences | the Integrator's manifest-declared secret bindings, materialized only at the dispatch boundary (ADR-0009, § 7) |
| a provider-named route (`/webhooks/paystack`), task, queue, column, setting key, feature flag or table | Integrator ingress at `/ingress/{connector_key}/{capability_id}`; the product receives a typed, provider-neutral observation |
| a provider-named string inside a business decision — status mapping, error-code translation, currency scale, retry eligibility | the connector, which translates its wire vocabulary into the contract's vocabulary before the product sees it |
| a "which provider is configured?" read anywhere on a request path | nowhere. A product that can ask is a product that will branch |

A product legitimately holds the *contract* vocabulary — capability ids,
command payload fields, outcome statuses — plus an opaque Integrator
correlation reference. It never holds the provider's.

**8.3 Configuration selects the adapter; an ADR selects the owner.** Restating
§ 4's last paragraph, because the outbound direction makes it easy to lose:
moving payout traffic between two connectors is a binding change and is
legitimate. Moving *who decides a payout* is not configurable at all, and needs
an accepted ADR — ADR-0061 § 1 is that ADR for payouts.

**8.4 Known divergence at amendment.** The SPI has nowhere to declare a command
payload. `dotmac_integration.spi.CapabilityDeclaration` carries
`capability_id`, `config_schema` and `modes`; `DispatchRequest.payload` is an
unvalidated `dict[str, object]`. Configuration has a declared schema and
commands do not — which is precisely why 8.1 was breached without any gate
noticing. Two shipped capability families have each grown two dialects:

- **payments** — Paystack's `{"action", "params"}` envelope, with a provider
  reference DERIVED from the engine idempotency key and a connector-owned wire
  scale that refuses `currency_minor_units`, against Flutterwave's and Remita's
  flat per-capability payload with a PRODUCT-minted reference and a REQUIRED
  `currency_minor_units`;
- **`messaging.send.v1`** — `meta_whatsapp`'s
  `send_text | send_template | send_media` with a `recipient` param, against
  `meta_social`'s `send_direct_message | reply_to_comment` with `recipient_id`
  plus `channel`.

ADR-0061 § 4 records the payments case in full and its § 5 names the closure
sequence. Until a declared command payload exists, 8.1 is a rule the gates
cannot see.

### 9. Connector completeness is Dotmac capability parity, never provider surface parity

**9.1 The definition.** The connector ecosystem is complete when **every
capability the Dotmac ecosystem needs has an implementation, and every
capability that matters has more than one interchangeable provider behind it.**
Completeness is measured against Dotmac's capability contracts, in the
direction of substitutability.

**9.2 What it explicitly is not.** It is not wrapping every endpoint a provider
happens to expose. A provider's catalogue is that provider's product strategy;
importing it wholesale builds unreviewed surface, invents capability ids nobody
asked for (8.1), and — where the surface moves money or publishes on someone's
behalf — ships code whose first execution is also its first review. "The
provider has an endpoint for it" is not a requirement. This is ADR-0017's
scarce-resource rule applied to connectors: the constraint is a consumer, not
an endpoint.

**9.3 The corollary, already in force.** Three outbound surfaces are
deliberately withheld because no product consumer exists. This amendment
records that as compliance, not backlog:

| Withheld | Connector | Present declared surface |
|---|---|---|
| LinkedIn outbound (publish, message, lead write-back) | `dotmac-connector-linkedin` | INGRESS-only: `social.activity.observation.v1`, `marketing.lead.observation.v1`; declares deny-all provider egress |
| Mono writes (payment initiation, account actions) | `dotmac-connector-mono` | POLL-only: `banking.transaction.observation.v1` |
| Flutterwave v4 transfers/payouts | `dotmac-connector-flutterwave` | DELIVERY on `payments.intent.v1` and `payments.refund.v1` only |

Adding any of them is a capability-parity decision under 9.1, taken when a
named product owner asks — and, per 8.1, implemented as the EXISTING contract
(`payments.payout.v1` for the Flutterwave case) rather than a new
provider-shaped id.

**9.4 A withheld capability is declared, not merely absent.** ADR-0032's rule
applies: unobserved is unknown, never absent. A connector that withholds a
surface records it in its `EXTRACTION.toml` — the capability id it would
implement, and the fact that no consumer has asked — so "not built" is a
reviewable statement rather than a silence indistinguishable from an oversight.
`dotmac-connector-flutterwave`'s `withheld_capabilities` is the shape. It named
two invented provider-shaped ids and is corrected to `payments.payout.v1` in
the same change as this amendment, with the previous entry preserved in a
comment beside it.

## Decision amendment — 2026-08-24 (correction to the same day's §§ 8–9: where the schema lives, how a version changes, and what a capability exposes)

§§ 8–9 above named the disease correctly and pointed at the wrong organ. § 8.4
recorded that `dotmac_integration.spi.CapabilityDeclaration` has no command
schema and left the impression that adding one there would close the gap. It
would not. §§ 10–12 correct that, and each says which earlier sentence it
supersedes. Nothing in §§ 1–9 is deleted; the earlier framing stays readable so
the correction is legible as a correction.

### 10. The canonical schema belongs to the capability's OWNING DOMAIN

**10.1 The correction, and why the obvious placement is wrong.** A schema
published by each connector does not prevent drift — it makes drift
machine-readable. Two connectors serving one capability id would simply declare
two different, individually valid schemas, and the engine would have no ground
to prefer either; the divergence § 8.4 records would become a documented
divergence rather than a refused one. Machine-readable disagreement is still
disagreement.

The schema therefore belongs where the MEANING is owned:
`dotmac_integration.capability_registry.CapabilityContract`, the declaration
the owning business application publishes and the Integrator validates but
never mints (§ 7; the module hosts the vocabulary and enumerates none of it).
There is one schema per capability id because there is one owner per capability
id, and the registry already refuses a second declaration of the same id
(`DuplicateCapabilityDeclaration`).

**10.2 What `CapabilityContract` gains.** Five additions, all owned by the
declaring domain:

| Field | Holds |
|---|---|
| `command_schema` | the payload a product may send for a DELIVERY capability |
| `result_schema` | the normalized outcome body a connector may return |
| `observation_schema` | the typed observation an INGRESS/POLL capability yields |
| a canonical contract digest | a stable digest over the canonicalized schemas, so agreement is a comparison rather than a re-derivation |
| deprecation / replacement metadata | whether this version is deprecated, which capability id replaces it, and the window after which it is retired (§ 11) |

**10.3 What `CapabilityDeclaration` keeps, and what it may only CLAIM.** The
connector-side declaration keeps `capability_id`, `config_schema` and `modes` —
connector CONFIGURATION and executable modes, which are genuinely per-connector
facts. It gains the ability to CLAIM the domain contract's digest and nothing
else. A connector never publishes a schema for a capability it merely
implements; a manifest is a claim to implement, never a claim to define, and
that rule now covers the payload as well as the id.

**10.4 The required gate.** One unit of work, not five loose checks. Recorded
here as an OBLIGATION, not as an existing control — ADR-0018 forbids claiming
otherwise, and none of it exists today:

1. **Command validation before enqueue** — `execution.enqueue_delivery`
   validates `payload` against the contract's `command_schema` before a row
   exists, so an invalid command never becomes a queued effect.
2. **Connector digest agreement at composition AND at binding** — the digest a
   `CapabilityDeclaration` claims must equal the installed contract's digest,
   checked in `capability_registry.require_implements_only_declared` (the
   composition side) and again in `require_declared_for_binding` (the binding
   side). Both, for the reason the SPI already checks its three declarations
   three times: a distribution can be installed after composition ran, and a
   binding can be activated long after startup.
3. **Result validation before settlement** — the normalized outcome body is
   validated against `result_schema` before `dispatch.settle` writes the
   claim-guarded UPDATE, so a connector cannot settle a delivery with a shape
   no product can read.
4. **Observation validation before inbox recording** — validated against
   `observation_schema` before `ingress.record_batch` (and the polling path's
   equivalent settlement) commits the batch, so an unreadable observation is
   refused at the boundary rather than discovered by a product's projector.
5. **A schema change takes a new `.vN` capability id.** A published contract
   version is never redefined in place (§ 11).

**10.5 Sensitivity proofs.** ADR-0018 requires a detector to prove it bites, so
the gate ships with planted failures rather than only with passing fixtures:
a connector claiming a digest that does not match the installed contract; a
capability declared with a missing schema where its modes require one; a
command payload that violates `command_schema`; and a result body that
violates `result_schema`. A fake connector deliberately diverging from the
contract is the fixture, exactly as § 8.1's enforcement note anticipated.

**10.6 Supersedes.** § 8.4's implication that the missing declaration surface
is `CapabilityDeclaration`, and ADR-0061 § 5 step 1's "owned by the declaring
side" phrasing, which was right about the owner and silent about the artifact.
The gap § 8.4 records is real and unchanged; only its closure moves.

### 11. A published contract version is SUCCEEDED, never redefined

**11.1 The rule.** Once a capability id is published and bound anywhere, its
schemas are frozen. A change is a new `.vN` id with its own contract, its own
digest and its own owner declaration; the old id gains deprecation metadata
naming its replacement, is retained for a BOUNDED compatibility window, and is
then retired. `CapabilityContract.contract_version` already treats `.v1` and
`.v2` as two contracts one owner may publish independently — this makes that
the only way a contract changes.

A retirement without a recorded date is a compatibility window that never
closes, so the deprecation metadata carries the obligation, and both the
migration and the retirement are reviewable diffs.

**11.2 `messaging.send.v1` is repaired by succession.** § 8.4 recorded its two
dialects (`meta_whatsapp`'s `send_text | send_template | send_media` with
`recipient`, against `meta_social`'s `send_direct_message | reply_to_comment`
with `recipient_id` plus `channel`) and left "close the divergence under the
shared id" as the implied fix. That would redefine a published contract, and it
is superseded. The canonical successors are:

| Successor | What it means |
|---|---|
| `messaging.direct.send.v2` | provider-neutral DIRECT delivery, with a DISCRIMINATED content shape (text / template / media) rather than two disjoint action vocabularies. This is what replaces `send_text` / `send_template` / `send_media` and `send_direct_message` at once |
| `social.comment.reply.v1` | a public Facebook/Instagram comment consequence, which is a different business act from a direct message and always was — § 8's own note that `reply_to_comment` "may well deserve its own contract" is now the decision |
| `social.profile.read.v1` | caller-initiated profile OBSERVATION, served through a REQUEST mode: an on-demand read that returns a typed observation to its caller |

Two obligations follow and are recorded rather than assumed: Sub migrates its
outbound messaging to the successors, and `messaging.send.v1` is retired at the
end of its compatibility window rather than left standing as a third
vocabulary.

**11.3 Known gap at amendment.** `spi.ConnectorMode` is a CLOSED union of
`INGRESS | POLL | DELIVERY`, and REQUEST is not a member. `social.profile.read.v1`
therefore cannot be served today: `dotmac-connector-meta-social`'s dossier
already records the same fact from the connector side ("it needs an SPI
capability that returns typed observations for an on-demand request"), because
DELIVERY returns an `Outcome` with no result body and POLL returns
`InboundEvent`s on the engine's schedule. Adding REQUEST is an SPI change that
obliges the engine to supply the request/response machinery, and it is a
prerequisite of `social.profile.read.v1`, not a detail of it.

### 12. A capability exposes product MEANING, never provider workflow

**12.1 The rule.** A capability's payload carries the business act and the facts
the product owns. It never carries the steps a particular provider needs to
perform it. `payments.payout.v1` exposes: `submit_payout`, a PRODUCT payout
reference, exact money (an exact decimal amount with an explicit currency), a
provider-neutral destination, and idempotency plus correlation identifiers.
That is the whole product-visible surface.

Paystack's `resolve_bank_account` and `create_transfer_recipient`, and
Flutterwave's direct-transfer particulars, are INTERNAL connector steps. A
product that orchestrates "create the Paystack recipient, then initiate the
Paystack transfer" versus "send the Flutterwave transfer" has to be released
again to change a binding — which defeats the entire ruling the binding exists
to serve (ADR-0061 § 3). Each connector performs whatever sequence its wire
requires, behind one command.

**12.2 The same test for the other payment capabilities.** `payments.intent.v1`
and `payments.refund.v1` are held to it identically. Provider customer
creation, provider recipient codes and provider transfer references are
normalized RESULTS (returned under `result_schema`, § 10.2) or connector
internals. They are not separate product-visible provider actions — unless a
genuinely independent lifecycle requires one, and that must be ARGUED in an
accepted record rather than assumed from the existence of a provider endpoint,
which is § 9.2 applied to command surface instead of connector coverage.

**12.3 Supersedes the "both refusals are locally correct" framing.** § 8.4, and
ADR-0061 § 4 D3, concluded that Paystack's derived reference and refused
exponent were locally right, that Flutterwave's and Remita's product-minted
reference and required exponent were locally right, and that the divergence was
therefore a stand-off nobody could be blamed for. The local observations remain
true and the conclusion does not survive: with § 10 the payload question is
answered ONCE, by the domain contract, and each connector adapts to it
internally. Paystack keeps deriving its provider reference and keeps applying
its own wire scale — those are provider protocol, performed inside the
connector, from the contract's exact money and stable reference — and it
ignores what it cannot use rather than refusing the command that carries it.
Flutterwave and Remita derive their own required fields the same way. Neither
connector is asked to look like the other, and neither product is asked to know
which one it is talking to.

## Decision amendment — 2026-08-26 (caller-path parity: an independently released caller binds to a PINNED published contract)

**Scope — this is the ruling, not a summary of it.** This amendment binds
**callers that cannot deploy atomically with their destination**: an
independently released client, an asynchronous sender, a mobile artifact in an
app store, a scheduled job in another repository, a connector shipped on its own
cadence. It is **not** a blanket rule for every caller. A caller that ships in
the same artifact as its destination, in the same deploy, against the same
build, already has parity by construction; adding a pinned-contract ceremony
there buys nothing and would dilute the rule where it matters.

### 13. A caller that cannot deploy atomically with its destination binds to a pinned published contract

The hazard is specific and it is not "the API changed". It is that **the caller
and the destination are on different clocks**, so at every moment some deployed
caller is running against a destination it was never built against — and nothing
in either repository's tests notices, because each side is internally
consistent.

Three instances, all measured in the 2026-08-26 fleet audit:

| Instance | What broke | Why no test caught it |
|---|---|---|
| **The vendor-auth 404 outage** (`dotmac_sub` draft PR #2722, *"fix(vendor-auth): restore the JSON API contract the field app calls"*) | A JSON API contract the shipped field application calls was changed on the server. The application is an installed artifact and could not be redeployed with it. | Server tests asserted the *new* contract. The caller lives in another tree and is not built, run or asserted by them. |
| **CRM's dead webhook senders** (four of them, recorded in the same audit) | Outbound senders emitting to receivers that no longer exist. Delivery kept "succeeding" into nothing. | A sender's own tests assert that it sent. Nothing asserted that anything was listening. |
| **The `on_break` / `work_order_id` field-mobile drift** | `field_mobile/lib/features/location/location_cadence.dart:16` serializes its shift state to the wire value `'break'`; `dotmac_sub`'s own `app/models/team_inbox.py:58,1640` declares the enum member and the DB `CHECK` constraint as `'on_break'`. Two spellings of one value, one on each side of the wire. | Each side round-trips its own spelling in its own tests. Neither test ever sees the other's string. |

**The rule.** Such a caller binds to a **published contract version, pinned
exactly** — a version identifier with immutable coordinates, in the sense hard
rule 30 already requires of a release claim. Not "the current API". Not a branch
name. Not "whatever `main` serves". The destination publishes versions and
succeeds them rather than redefining them (§ 11); the caller names the one it
was built against.

**And the binding must be NON-VACUOUS.** This half is the one the three
instances above actually failed, and it is why "we have a contract" was true in
each case and useless in each case. A binding is non-vacuous only when it can
**fail**:

1. **A test exercises the real caller shape against the pinned contract**, not a
   fixture the caller's own code authored. A test where both sides are generated
   from the same local constant proves the constant equals itself.
2. **The contract's identity is checked, not just its presence.** A check that
   an endpoint exists, or that a payload is non-empty, does not test the
   property it is named for — the same failure ADR-0018's 2026-08-26 amendment
   names in a release pipeline.
3. **A sender proves a receiver.** An outbound integration's parity test names
   the consuming contract and fails when nothing accepts it. "Delivery
   succeeded" is a transport fact and is not evidence of a caller path.
4. **The vocabulary is compared across the wire, not within one side.** The
   `on_break` case is the shape: a parity test asserts the caller's serialized
   value against the destination's declared accepted set, so two spellings of
   one value fail on the day the second one is written.

A binding that cannot fail is not a binding; it is a description of one. Where a
caller path has no such check, it is an **unmonitored region** and must be
recorded as one (ADR-0018), never described as covered.


## Enforcement and evidence

- Import-linter contracts `Modules must not import the assembly` and `Modules
  are independent of each other` enforce the package direction.
- `ModuleManifest` plus the composed migration gate enforce one namespace and
  lineage per installed stateful module.
- The fleet-decomposition destination guard requires `integration-external` to
  resolve to a Starter module. A deployment or assembly name cannot satisfy
  that code-location invariant.
- ADR-0010's adapter checks keep API and webhook entry points out of the
  decision layer.
- ADR-0014's idempotency ledger and the product-owned inbox/outbox are the
  synchronization primitives; they do not become domain owners.
- Each adopter must add contract tests proving a remote payload cannot bypass
  the local owning service, plus drift detection and idempotent repair for every
  projection.
- An existing direct cross-application writer is retired behind an ADR-0018
  two-directional ratchet with a sensitivity proof.
- Product architecture tests ratchet direct provider clients, provider-named
  routes/tasks/configuration and provider credentials to zero as Integrator
  capabilities adopt them.
- Integrator contract tests discover a temporary connector distribution from
  package metadata, reject undeclared/duplicate capabilities and incompatible
  SPI versions, and prove the core contains no provider catalogue. Every
  connector has replay, retry/idempotency, secret-redaction and sensitivity
  canaries against the shared SPI.

**Added 2026-08-24, and stated as gaps rather than as guards.** ADR-0018
forbids claiming an exemption or a control that has no enforceable premise, so
the amendment's §§ 8–9 are today **review discipline, not automation**, and the
missing machinery is named:

- **8.1 has no gate.** Nothing compares two connectors' payload handling for a
  shared capability id, because there is no declared payload to compare against
  (8.4). A gate becomes possible only once a schema exists to compare against;
  the natural check is that every connector declaring a capability agrees with
  the ONE schema its owning domain published, driven with a deliberately
  divergent fake connector as its sensitivity proof.
  *(Corrected 2026-08-24: this bullet originally located the missing schema on
  `CapabilityDeclaration`. § 10 puts it on the domain-owned
  `CapabilityContract` and § 10.4 names the five enforcement points the gate
  comprises. The bullet's substance — there is no gate today — is unchanged.)*
- **8.2's product-side list is partly ratcheted, partly not.**
  `docs/inventories/external-connector-sources.md` and its ratchet already
  count `http_client`, `webhook_surface`, `provider_credential`,
  `connector_task`, `sync_checkpoint` and `delivery_retry` per repository —
  rows 2, 3 and 4 of the table. Rows 1, 5 and 6 (a provider conditional, a
  provider string inside a decision, a "which provider?" read) are **not**
  measured anywhere, and this amendment does not pretend otherwise.
- **9.4 is enforced only where a connector already declares it.**
  `dotmac-connector-flutterwave`'s boundary test asserts
  `withheld_capabilities` is non-empty; no gate requires the key of any other
  connector, so a silently withheld surface stays silent. The dossiers for
  `dotmac-connector-linkedin` and `dotmac-connector-mono` record their withheld
  surfaces in prose in the same change; making that a required field is a
  separate, reviewable ratchet.
- **ADR-0062 § 5 D1 applies here too:** no check stops a module shipping a
  metrics exporter.
- **Where these clauses are written down, and where they are not.** They live
  inside `AGENTS.md` hard rule 28 (application independence and Integrator
  ownership) as lettered clauses (a)–(h); no new numbered rule was created for
  them, because they are that rule's subject. `CLAUDE.md`'s hard-rules index
  carries exactly one summary paragraph per `AGENTS.md` rule and indexes no
  rule's individual clauses — checked 2026-08-24 — so it is deliberately NOT
  updated here; updating it would be the first sub-clause entry in an index
  that has none. When the § 10.4 gate actually lands, its exact test references
  are added to rule 28's clauses, still without a new rule number.

## Consequences

- Applications remain deployable, upgradeable and recoverable without another
  application's database being available.
- Shared modules stay product-neutral and independently publishable.
- The same real-world request may have a remote authoritative record and a
  local work record. Their provenance is explicit; their lifecycles are not
  conflated.
- Integration work includes inbox/outbox, idempotency, drift detection and
  repair. A synchronous ORM shortcut is no longer an admissible substitute.
- ERP's ERPNext/CRM-owned ticket rows are archived and retired from its
  operational schema after required local correlations move to opaque
  Integrator references. The remaining ERP-local rows may cut over to
  `dotmac-ticketing` after the E8 tenancy/composed-lineage gate.

## Alternatives rejected

**One shared database for all applications.** This collapses deployment,
authorization and failure boundaries and lets one application bypass another's
service owner.

**A shared module table used by several applications.** A module is reusable
code installed into an application, not a cross-application datastore.

**Provider branches in the shared module.** They turn the shared owner into a
hardcoded integration catalogue and require a module release whenever a product
adds an application.

**Provider branches in the Integrator module or assembly.** Moving the same
conditional tree to another repository is relocation, not reuse.
Package-metadata discovery plus capability binding keeps both artifacts open
without hardcoding installed providers.

**Integrator engine code owned by the thin assembly repository.** Independent
deployment does not create a fourth reusable-code destination. It would bypass
Starter's module extraction, release, lineage and conformance machinery and
repeat the implementation/deployment conflation already solved by the vendor
control plane. The assembly pins and runs the engine; the Starter module owns
it.

**Last-write-wins status synchronization.** It hides ownership conflicts and
makes ordering or retry determine business state.

## Decision amendment — 2026-09-03 (provider-neutral provisioning contract)

The Integrator SPI gains a fourth closed executable mode, `PROVISION`, at SPI
1.5. A connector declaring it supplies exactly one handler with typed `plan`,
`apply`, `observe` and `cancel` operations.

The owning product authors desired state and the complete ordered plan. The
connector may validate it and execute its steps against an external engine; it
may not insert, remove, reorder or rewrite steps. Integrator checks the plan
hash and exact returned step tuple because it is the role that sees both the
owner-authored command and connector response. A connector result is transport
evidence, never authoritative product lifecycle state.

This amendment authorizes the contract surface only. Durable provisioning
operations, leasing, retries, reconciliation, migrations, assembly bindings and
runtime activation require later changes owned by their existing authorities.
The first slice therefore ships a provider-free conformance handler and a
persistence-free invocation boundary. It changes no product, deployment or
Platform Control Plane path.

Source comparison and the reasons the archived stateful engine was not reused
are recorded in `docs/inventories/integration-provisioning-sources.md`.

## Decision amendment — 2026-10-07 (bounded synchronous query contract)

The Integrator SPI gains a fifth closed executable mode, `REQUEST`, at SPI 1.6.
It serves caller-initiated read-only capabilities whose id selects one typed
operation. A request cannot carry an arbitrary provider URL, path, method or
headers. The owning domain's existing `command_schema` validates request input
and its `observation_schema` validates normalized success output; reusing those
slots preserves existing capability digests and product-port descriptor v3.

`QueryRequest` carries an opaque Integrator installation id so a process-global
connector can isolate reusable provider sessions without learning product or
tenant identity. Config and materialized secrets are immutable and repr-hidden.
Failures use a closed provider-neutral status set and may not carry a provider
body, session, credential or partially normalized observation.

General retry/backoff is owned by `dotmac-integration`: two attempts by default,
five at most, and only `provider_unavailable` or `timeout` are retried. The
connector owns provider-session recovery and may perform one internal 401/403
re-authentication-and-replay inside a single module attempt. The invocation is
synchronous and persistence-free; it creates no startup dependency, queue,
table, migration, product route or assembly authentication decision.

The qualifying-source and greenfield findings are recorded in
`docs/inventories/integration-request-sources.md`.

## Decision amendment — 2026-11-03 (§ 2 bounded ruling: composition packages)

**Status of this amendment:** Accepted 2026-11-03. Michael approved this text
on 2026-11-03, with the S15 posting package consuming Billing's facts as a
message schema (14.6).

**Scope — this is the ruling, not a summary of it.** § 2 says a module "never
imports the consuming assembly or another business module". This amendment
creates **one bounded exception** to that sentence, for a new and narrow kind of
package, the **composition package**, and names the only two that exist. It
does not loosen § 2 for any other module. Every other module stays in the
*Modules are independent of each other* import-linter contract unchanged.

**WIDENING (explicit).** Until this amendment, only an assembly could compose
two business modules. After it, a composition package may import a **named
owner list** of other modules' public surfaces. This is a widening of § 2 and of
the import-linter independence contract named under *Enforcement and evidence*.
It is recorded here, not implied by an implementation.

### 14. A composition package composes named owners and owns nothing but instance state

**Why.** Money lifecycles in a thin-client deployment span several owners
(Billing, Payments, Approvals, Collections, Service Access Policy, durable
timers, fulfillment, imports). Each lifecycle is an explicit owner-coded state
machine. Two ways to place them were rejected. Placing them in the assembly
repeats them in every adopter and keeps the client thick. A port-only package
with no imports would redeclare every owner's contract types and need a
translator per adopter, which duplicates published contracts (§§ 10–11). A
general workflow engine is not the answer either: ADR-0040 keeps every domain
state machine out of `dotmac-workflow-runtime`.

**14.1 What a composition package may import.** Only:

1. the kernel, as any module may; and
2. the **public surface** of each owner on its named owner list (14.6). The
   public surface is the names exported by the owner package's top-level
   `__all__`, meaning its published contracts and service functions. It never
   includes the owner's `models`, `migrations`, `manifest` internals, an
   underscore-prefixed module, or any name not in `__all__`.

It never imports an assembly, a product, a connector plugin, another
composition package, or a module not on its list. No module, connector or
other composition package imports a composition package. Only an assembly
does.

**14.2 What a composition package may own.** Lifecycle **instance state only**:
one row per lifecycle instance, carrying its state, a deadline value, a reason,
the policy version and the definition version it runs under, and opaque
references to the owners' records. A deadline value is a column, not a clock:
the deadline is scheduled and fired through `dotmac-durable-timers`.

**14.3 What a composition package must never own.**

- **No engine mechanics.** No lease, claim, retry, scanner, attempt, timer or
  dead-letter table, and no wall-clock reaper. Retry and dead-letter come from
  the kernel outbox relay. Deadlines come from `dotmac-durable-timers`. A
  multi-step external leg with compensation is a `dotmac-fulfillment` run.
  Approval decisions come from `dotmac-approvals`.
- **No money facts or balances.** No posted amount, balance, allocation,
  settlement, available credit or accounting fact is stored by a composition
  package. Those are written only by their owner (Billing, Payments,
  Accounting) through that owner's command. A requested amount carried on a
  pending instance is an un-applied command parameter inside a fingerprint, not
  a fact; reads of a position go to the owner.
- **No product or provider literals.** No product name, provider name, plan
  name, deployment mode or `is_<product>` switch (§ 4). Policy (for example an
  allocation order or a waiting deadline) is a versioned policy value entered
  in the UI, not a constant.
- **No transaction ownership.** Every command takes the caller's `Session`,
  calls owner services that flush only, and never commits or rolls back. The
  assembly owns the single caller transaction (ADR-0020, 2026-10-15
  amendment).

**14.4 One package per deployment boundary.** A deployment installs at most one
composition package. It is installed by that deployment's assembly, in that
deployment's own database and lineage, like any module (§ 2). Two applications
never share one composition package's rows (§ 1).

**14.5 Enforcement (required in the package's first code slice).** The
exception has an enforceable premise (ADR-0018) only when all of these land
with the package and each is shown to fail against a planted violation:

- an import-linter contract, or a companion architecture test, that refuses any
  import outside 14.1, including a private or non-`__all__` name of a listed
  owner;
- the package's manifest declares a **table allowlist**, and an architecture
  test refuses any owned table or column outside 14.2, including any lease,
  claim, retry, scanner, attempt, timer or dead-letter table and any amount or
  balance column. The model is `tests/architecture/test_workflow_runtime_module.py`
  ("cannot execute product effects or own transactions");
- an architecture test refuses product and provider literals (§ 4);
- an architecture test refuses `commit`/`rollback` on the caller session; and
- the composition package is added to a contract that forbids every other
  module, connector and composition package from importing it.

Until those checks exist in the tree, a composition package is not
installable, and the exception is not claimed for it.

**14.6 The named composition packages and their owner lists.** These two, and
only these two. A third composition package, or an addition to either owner
list, needs a new dated amendment to this ADR.

| Composition package | Deployment boundary | Named owner list (public surface only) |
|---|---|---|
| **Flows package** (proposed name `dotmac-money-flows`) | The Sub deployment | `dotmac-billing`, `dotmac-payments`, `dotmac-approvals`, `dotmac-collections` (contracts only), `dotmac-service-access-policy` (contracts only), `dotmac-durable-timers`, `dotmac-fulfillment`, `dotmac-imports` |
| **S15 posting package** (name not yet allocated) | The ERP deployment | `dotmac-accounting`. **No `dotmac-billing` import.** Billing's facts are consumed only as Billing's published accounting-fact **message schema**, pinned by capability id and contract digest (below) |

For the flows package, "contracts only" means the package may use that owner's
published contract types but not call its services. Collections remains the
dunning owner and receives observations; only the access owner changes service
access (Service Access Policy signals, Sub enforcement).

For the S15 posting package, Billing is **not** on the import list, and ERP
never installs the `dotmac-billing` distribution, as code or as a composed
module. ADR-0020 A6 ("ERP installs none of the three") stands. Billing's facts
cross to ERP as a message, as § 3 requires:

- **Owner of the schema.** Billing owns the meaning of an accounting fact, so
  Billing authors the schema (§ 10.1). It is published as the
  `observation_schema` of a domain-owned `CapabilityContract` with a canonical
  contract digest (§ 10.2). The application where Billing is installed declares
  that contract to the Integrator through its product port. A connector claims
  the digest and never defines the schema (§ 10.3).
- **Versioning.** The capability id carries the version (`.vN`). A published
  version is never redefined; a schema change is a new `.vN` id, succeeded
  under § 11.
- **Transport.** A connector on the `dotmac-integration` SPI polls Billing's
  public ordered fact query (§§ 6–7). The Integrator validates every
  observation against the schema before recording it (§ 10.4, item 4), and
  delivers it to ERP's ProductObservation receiver. There is no second
  envelope.
- **ERP side.** The posting package pins the exact capability id and contract
  digest it was built against (§ 13). It validates each received observation
  against that pinned schema before its own state machine accepts it. It holds
  the pinned schema as data, never as a Billing Python type. A parity test
  compares the pinned schema and digest with Billing's published contract and
  fails on any difference (§ 13, non-vacuous binding).

**14.7 What this amendment does not do.** It creates no package, namespace,
lineage, release, pin or adoption. It changes no owner's authority. It does not
make `dotmac-workflow-runtime` a money engine, and does not move any state
machine into it (ADR-0040). Each composition package still needs its own
dossier, manifest, release and the 14.5 checks before it is installable.

## Decision amendment — 2026-11-18 (§ 15 one Integrator deployment per application)

**Status of this amendment:** Accepted when Michael merges this change.
Michael ruled the topology on 2026-11-18 (decisions D1-D13, all as
recommended). This is wording only. It creates no code, package, table, release
or deployment, and it enables no connector.

**15.1 Topology.** Each composed application runs its own companion Integrator:
a separate `dotmac_integrator` workload with its own image, process, database
and roles, and OpenBao workload identity. Platform CP is an application like the
others and has its own companion. There is no separate shared Integrator. The
companion's counterparty is its own application, through that application's
provider-neutral product and query ports. The decision is taken before the first
Integrator binding is enabled in production, so cutover connectors land in
their final home once.

**15.2 What this supersedes in §§ 6 and 7, by name.**

- § 6 says "Products do not each compose `dotmac-integration`; doing so would
  duplicate credential ownership, provider-account rate limiting, backoff and
  idempotency." The *rationale* is superseded: one instance is no longer the
  mechanism that prevents that duplication. The *prohibition on composing
  in-process* stands unchanged: a product never imports, loads or composes
  `dotmac-integration` or a connector distribution. A companion is a separate
  image and process.
- § 7's "the one Integrator module installation composed by `dotmac_integrator`"
  becomes: one installation per Integrator deployment. The
  `(installation, capability)` uniqueness rule holds within a deployment, and
  one provider account is never installed in two deployments.

**15.3 The ownership rule that replaces the single instance.** One provider
account is owned by exactly one Integrator deployment, which therefore alone
holds its credential, rate limit, backoff and idempotency state. An application
that needs an account it does not own reaches it through the owning
application's port. Credential ownership, rate limiting, backoff and
idempotency therefore remain single-owner, which is what § 6 protected.

**15.4 Rules that follow.**

- The product never refuses to start because its companion is absent. A
  companion failure degrades to an ageing outbox and an alert. The companion is
  a separate deploy unit with its own health gate.
- The companion's image is bound late as a deploy value entered in the
  deployment UI, never pinned in the product repository. Adding or changing a
  provider still does not release the product (§ 7).
- The companion's database is never the product database or a schema inside it.
  On a shared Postgres server it is a separate database with separate roles,
  and the product role has no CONNECT to it.
- Platform-owned key material, including the licence signing key, is never
  co-located with a product's companion. A licence check stays in the product
  kernel. The companion is at most an untrusted transport.
- First-party channels (platform to application, application to application,
  for example Billing to ERP under § 14.6) are not provider connectors. When a
  companion carries one, it obeys every rule above. ERP v2's companion pulls
  Billing's published facts through the resource API exposed by the Sub
  deployment (D13), where Billing is installed (§ 14.6).

**15.5 WIDENING and gaps (explicit).**

- A companion on the application's host means host-level access to the
  application also reaches that application's provider credentials. This is
  accepted for application-owned providers only, at the same trust tier as the
  application database already on that host.
- Network egress is reported, not enforced. Projection today is the union over
  installed manifests, so every companion projects every provider host until the
  module narrows projection to enabled installations and the network is split
  per application. No deployment is to be called egress-isolated before that
  hardening, which follows the first companion.
- Licence delivery and enforcement are new feature work and stay parked. Only
  the shape is reserved: the companion is the deployment's only egress and would
  pull platform traffic outbound-only.

- **Offline principle (D8, recorded now, implemented later).** A deployment that
  cannot reach the platform fails static: it keeps its applied licence until
  expiry plus grace, then switches off licensed capabilities only. It never
  gates the subscriber data plane (RADIUS authentication, payment receipt,
  outage handling), and a revocation list has no maximum age by default. The
  grace length is decided later.
- **Operator identity (D12).** Each companion keeps the kernel `platform_auth`
  with a CLI bootstrap per companion: a single operator and no second-person
  step. Federation to the IdP is later work.

**15.6 Verification.** A connector's cutover is verified by rails, never by a
shadow, side-by-side or N-day gate: a backtest over recorded data, saved golden
tests, a one-shot real-record preview, and a guarded enable of one binding with a
target cap and a disable-binding kill switch. The incumbent writer is sealed
before a binding becomes writable.

**15.7 S11 clarification.** (Superseded 2026-11-22: `dotmac-delivery-smtp` was retired in favour of `dotmac-connector-smtp` in one net-zero transfer, approved by Michael; the text below is the original record.) `dotmac-delivery-smtp` stays in-product. The recorded
transfer of the `outbound_transport` baseline from 0 to 1 retires to
`dotmac-connector-smtp`, read as hosted in Academy's companion Integrator, and
the baseline then returns to 0 with cutover evidence. Academy A4 (the transport switch onto `dotmac-delivery-smtp`) lowers Academy's `outbound_transport` count in the same change, with cutover evidence; that is the paired half of this transfer. The Starter S1 condition is not met until the
Starter baseline is back at 0. Governance ADR 0011 (its
2026-11-18 amendment) records the same.

## Amendment, 2026-12-07 (§ 14.6): the S15 posting package is withdrawn

**Status of this amendment:** Proposed in this change and accepted on merge;
approved by Michael 2026-12-07. The authoritative text is the 2026-12-07
amendment in ADR-0020.

- The **S15 posting package** row in the § 14.6 composition table is withdrawn.
  An ERP deployment may compose `dotmac-billing` (billing only) for ERP-native
  receivables, so "ERP never installs the `dotmac-billing` distribution" no
  longer holds.
- Billing's facts reach the ledger as account-free posting consequences
  conforming to `accounting.posting.consequence.v1`, an intake schema owned by
  `dotmac-accounting`.
- **Superseded:** § 14.6's "Owner of the schema" bullet (Billing authors it) and
  its "ERP side" bullet (the ERP package pins the schema as data). Accounting
  owns the intake schema, and Billing conforms to it.
- § 14.3 (a composition package may not own balances, retry tables or attempts)
  covers composition packages only. Accounting is a module, so its intake rows,
  waiting rows and retry job are its own state and not a § 14.3 breach.
- **Stands:** `.vN` versioning (a published version is never redefined) and "no
  second envelope". The Integrator capability shape of the Sub-to-ERP transport
  is left to that transport's own amendment.

## Decision amendment — 2026-12-22 (§ 16 a module may use the named modules below it)

**Status of this amendment:** Proposed in this change and accepted on merge.
The owner approved, on 2026-12-22: "allow named use of the modules below them,
and let apps take a module together with what it needs."

### 16. Named, downward imports between modules

- This replaces "a module imports no sibling module". A module may import a
  module in a lower layer and call its public names in the caller's same
  transaction. No port, adapter or assembly wiring stands between them.
- Every permitted import is named one by one, as an `ignore_imports` line of
  `Modules are independent of each other`: `dotmac_upper.** -> dotmac_lower`.
  Direction is the `Modules import downward only` layers contract, which takes
  no exceptions. Equal modules never import each other.
- An edge also appears in the upper module's manifest `dependencies`, its
  requirements (with the earliest lower version that has the names it uses)
  and its release allowlist. Only names in the lower module's `__all__` are
  used, never a table class. Module schemas stay private: no foreign key,
  query or migration crosses them; the upper stores the id.
- An application that installs a module installs the modules below it. Screens
  and effects it does not want are switched off by surface selection and
  settings. A module never behaves differently because another one merely
  happens to be installed. Optional modules stay optional.
- Public names of a module with a named importer are add-only.
- Unchanged: row security, database roles, the caller owning the transaction,
  plane separation, vendor-only modules, and § 14 (one composition package per
  deployment composes equal modules).

**Enforcement:** import-linter contracts `Modules are independent of each
other` and `Modules import downward only`;
`tests/architecture/test_module_edges.py`, which plants each violation in a
temporary copy and asserts its refusal. A module name built while running is
visible to no static check. A composition package is not an independence member:
the same guard holds its named import list, one per package.
`test_module_edge_floors.py` reads each lower package as it was at the claimed
floor. `scripts/migration_gate.py` refuses an assembly that installs a module
without its dependencies' lineages on the same planes; it checks this
repository's assembly, and a product must run the same check on its own.

## Decision amendment — 2026-12-22 (§ 17 the integration module is composed into each application)

**Status of this amendment:** Proposed in this change and accepted on merge.
Agreed by the owner on 2026-12-22 for LOCAL versions. Live servers are unchanged
until a tested move is approved; until then the text it amends still describes
them.

This replaces 15.1, 15.2 and the companion rules of 15.4.

> An application composes `dotmac-integration` and the connectors it needs as
> ordinary modules, in its own database under row security. External calls run
> only in tasks on the application's one task runner, never in a web request.
> Provider credentials are sealed; only the process that makes the calls holds
> the key to open them. Running the same module as a separate program is a
> deployment choice and uses the same engine. One provider account belongs to
> exactly one application (15.3 stands). Verification stays as in 15.6. Platform
> signing keys never enter an application.

What this changes elsewhere in this record:

- §§ 6, 7 and 14.6: "the Integrator" means the integration module wherever it
  runs. The prohibition on composing it in-process is withdrawn.
- § 14.6: an ERP or Sub copy of the other's facts is read by the module in the
  application that keeps the copy.
- "Secret references" becomes "sealed secrets" (ADR-0009, amendment 2).
- 15.5: the companion's host-level widening is replaced by the widenings below.
  D12 has no companion to bootstrap. 15.7 reads "composed in Academy" where it
  reads "Academy's companion Integrator".
- Connectors still import only the integration SPI. Connectors stay plugins and
  adding one still changes no business owner's code.

**What gets weaker**, accepted by the owner: sealed provider passwords are in the
application's database and backups; connector code runs in the application's
image; there is no separate database login between application and integrator
(nothing equal replaces it); a break-in to the web process can misuse a live
connection, though it cannot read the password.

**Not yet built.** The amendment records the decision. Until the module has its
organisation column, its tasks on the runner and its callbacks, no application
may claim to run it composed.
