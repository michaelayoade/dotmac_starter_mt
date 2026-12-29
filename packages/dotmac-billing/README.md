# dotmac-billing

`dotmac-billing` is the single reusable owner of operational receivables. It
accepts immutable rated obligations and independently confirmed settlements,
owns invoice and credit-note meaning, posts immutable allocation/correction
effects, and derives separate per-currency receivable, available-credit and
prepaid-funding positions.

Subscriptions alone owns `RatedObligationOutputV1`; Billing neither defines nor
names that producer contract. Billing owns only its distinct
`AcceptRatedObligationV1` command, and an assembly maps between them.

It is not a general ledger, PSP connector, subscription scheduler, collections
policy engine, renderer, file store, numbering engine or product consequence
owner. Applications install their own selected plane and synchronize through
the frozen V1 contracts; they never share `mod_billing` rows. Every public V1
command and fact is an immutable closed type. Every amount uses the
kernel-owned `dotmac_kernel.money.Money`; Billing does not publish a second
money type. `ReceivablePositionV1` is the account/currency aggregate with three
separate financial lanes. `ReceivableExposureV1` is the invoice-grained fact
with subject/service, service-period and due-date provenance that an assembly
may translate for Collections. Billing owns financial state at both grains;
reversal, refund and chargeback remain immutable movements that may reopen a
fact, not steady states. Its nested party, address, payment, line, tax/FX and
accounting-effect values are typed as well. Boundary
canaries reject `Any`, `object` and unshaped dictionaries.

Billing records one official artifact structurally per fact version and media
type. Physical repair is a separate typed command that names the exact current
relation, preserves the semantic digest, appends the replacement opaque file
relation and retains supersession evidence. Billing never stores or dereferences
file bytes. Artifact creation locks the invoice lifecycle and refuses a new
medium after cancellation; a pre-existing idempotent command still replays its
historical relation.

`get_current_settlement_allocation` observes one exact original allocation via
`GetCurrentSettlementAllocationV1` and returns frozen
`CurrentSettlementAllocationV1`. It locks the Billing account in the caller's
READ COMMITTED transaction, validates exact scope/account/group/settlement/invoice
and Money, live invoice issuance and settlement acceptance backing, and follows
linked deallocation and reversal effects. Its state is `current`, `reduced`,
`removed`, or `inactive_backing`; only `current` with the exact original and
remaining Money proves full present funding. Reallocation lacks an original
allocation pointer and is refused for that settlement/invoice pair. Missing,
malformed or ambiguous lineage and other isolation levels are refused. No
aggregate balance or immutable accounting fact substitutes for this check.
Re-observe before each product decision within the same transaction; a returned
observation is not a reusable admission token. Allocation command replay retains
its historical semantics. This source addition is not a published package.

Settlement replay preserves the published source-key and money/version
fingerprint algorithm. Billing additionally compares persisted account, funding
lane, confirmation evidence and exact source identifiers before returning a
settlement, including after a concurrent acceptance. A retry's `observed_at` is
transport receipt metadata and retains the original observation.

The database enforces Billing's internal relationship graph on both planes:
obligations and settlements belong to their account, document lines belong to
the same obligation/document pair, posting and allocation effects cannot cross
accounts, financial facts point to their source posting group, and artifact
repairs remain inside one semantic fact and media type. A rated-obligation
correction may append one same-account successor only before the obligation is
documented; after issuance, correction is a credit note.

The tenant plane requires `TenantScope`, `tenant_id NOT NULL` and forced RLS.
The platform plane requires `PlatformScope`, has no tenant column or RLS, is
revoked from `app_user`, and is reachable by `platform_api`.

Adopters relate their own subjects to Billing accounts with the public
`link_tenant_billing_account` or `link_platform_billing_account` migration
helper. The plane is named by the function, never selected by a boolean. The
tenant helper emits a composite Billing-account reference plus forced RLS; the
platform helper emits no tenant column or RLS and revokes all table and column
privileges from `app_user`.

Services accept a caller-owned SQLAlchemy session, mutate and flush only.
`dotmac_kernel.db` remains transaction authority.

Every Billing event code passed to the kernel outbox is declared on the module
manifest, including rated-obligation acceptance, document facts and artifact
relations, settlement acceptance, accounting facts, aggregate positions and
invoice-grained exposures. An architecture canary derives the emitted set from
the service and requires an exact match, so a new routing code cannot bypass
the manifest-owned vocabulary.

Expected withholding is frozen at issue. For each elected component of a
`dotmac-tax` determination (a positive amount evidenced by a Tax party
classification, which is how the election is expressed) the issuing transaction
writes one immutable `document_withholding_components` row. Billing selects no
rule and calculates no rate; it copies and later verifies Tax's result. A
withholding discharge is a draw on exactly one such row (composite foreign key on
the component identity, plus a guard that keeps the net accepted amount within
the frozen amount), so a discharge on an invoice that was not elected, with
evidence that differs from what was frozen, or above the frozen amount, is
refused. `apply_available_credit` may draw at most the outstanding receivable
less the undischarged frozen withholding. An invoice issued before components were frozen is brought under the same rule by `freeze_issued_invoice_withholding`, a
governed, idempotent, append-only command that takes the Tax determination as of
the issue date and binds it to the invoice's own line source. It requires the
`billing.withholding.freeze` permission, checked through an assembly-wired
`ActorPermissionReader` that authorizes the actor it is given: the route must use
`permission_guard("billing.withholding.freeze")`, pass the authenticated party it
returns as `actor_ref`, and wire the reader over `authorize_party`. It also needs
an assembly-wired `TaxSealReader` that returns Tax's sealed determination (the
rows are built from Tax's values). An opening-imported invoice is refused with
`withholding_freeze_opening_import_unavailable` until a party mapping exists. `WithholdingCashRequirementV1` quotes
the cash an invoice requires once a Tax-owned withholding amount is deducted; it
is not a discharge, cash or credit.

A customer who does not deduct what Tax expected leaves the frozen component
undischargeable. `release_withholding_component` (permission
`billing.withholding.release`, default role `admin`, same assembly-wired reader and
`permission_guard` rule as the freeze) appends a release row for the component's
residual, so the cash requirement becomes frozen minus discharged minus released; it
reduces no debt and posts nothing. `reverse_withholding_release` appends the inverse
while the invoice still has the room. Each release emits `billing.withholding.released.v1`
(ids only).

`get_account_statement` projects a sealed, read-only account statement over the
ordered ledger: opening balances, each posting group with its per-lane deltas and
running balances, closing balances and a digest a consumer can recompute. It
writes nothing and takes no lock.

The historical first release candidate is `0.1.0a1`; the current unreleased
development successor is `0.1.0a12` and requires
`dotmac-kernel>=0.1.0a105` plus
`alembic>=1.13` for its published migration/linking surface. Its wheel contains
`py.typed`, the manifest and the complete `bi` migration lineage.

Opening-window refusal recovery consumes the public
`dotmac_kernel.transactions.conflict_savepoint_requires_rollback` observer.
Kernel a98 introduced the module but a98 through a104 export only
`conflict_savepoint`; the rollback observer requires a105. Billing retains its
a89 namespace allocation. This dependency declaration is source preparation;
verified Kernel publication and hosted floor checks remain required before
Billing publication or adoption.


`ApplyAvailableCreditCommand` and `apply_available_credit` draw an explicit
positive Money amount from one account into one issued, noncancelled invoice.
They serialize the account, replay the exact command before checking current
funding, and create one allocation posting group with per-settlement edges.
Both the immutable account available-credit position and eligible source room
cap the draw. Only independently confirmed `available_credit` settlements fund
it; `prepaid_funding` is excluded. Sources sort by `occurred_at`, then UUID.
An exact, linear acceptance/reversal chain determines whether cash backing is
active: odd reversals exclude it, even reversals restore it, and ambiguous
identity/effects/branches fail closed. Direct settlement allocation shares
this backing and target guard. Existing accounting, position and exposure
facts/events carry the effects; this adds no event vocabulary or settlement.

The source is `dotmac_sub` commit
`c7707880232c9298ef89c24a1aea66d35bd3a1e6` (local inspected snapshot,
not a production revision claim),
`app/services/billing/account_credit.py::_source_payments` and
`AccountCreditApplications.apply`: account locking, per-currency account and
source room caps, deterministic source selection, and the
`min(remaining, settlement_room)` allocation loop. Source tests inspected:
`tests/test_account_credit_deposits.py::test_eligible_invoice_statuses_consume_credit_in_fifo_order`,
`tests/integration/test_account_credit_concurrency.py::test_two_applicators_cannot_spend_one_credit_source_twice`,
and `_source_payments` characterization in
`tests/test_opening_settlement_correction.py`. Fresh migrated PostgreSQL
canaries cover both Billing planes; these are new extraction evidence, not a
claim that Sub tests execute against this module.

This slice targets one invoice and an explicit amount. It does not port Sub's
automatic invoice sweep, reviewed opening positions, reserved-purchase or
legacy-payment metadata branches, noncash credit grants, issuance funding
reservations, or product-specific prepaid finalization. No new table, mutable
balance, external contract or sibling-product import is introduced.

The unpublished successor also adds `DraftDocumentLine`,
`CreateMultiLineDraftDocument` and `create_multi_line_draft_document`. This
command requires at least two accepted obligations with one account, Money
identity, subject, service, collection timing and service period. Explicit unit
prices and quantities must reproduce the rated amounts exactly. Tax snapshots
retain their obligation provenance and must reconcile exactly; FX must be
uniform. Issuance rechecks the aggregate and immutable authoring mode preserves
the distinction from the shipped single-line command.

The additive `bi_0002_multiline` migration introduces account-affinity line FKs,
immutable document authoring provenance and issued-invoice insertion refusal.
The additive `bi_0003_issued_line_freeze` extends insertion refusal to every
issued document kind and serializes edits, deletion and reparenting with
issuance by locking and checking both parents. Migration table locks drain
predecessor writers before function replacement, with a five-second lock
acquisition timeout. Credit notes stage
their initial line under a draft parent before issuance and fact creation in
the same transaction. Both earlier migrations and historical facts stay unchanged.
Exact credit-note replay precedes mutable receivable admission, including
after a full credit exhausts the invoice's outstanding amount.
Downgrade after explicit multiline authoring is refused. Heterogeneous invoices and
line-specific tax/FX wire attribution require a later contract design. See
`docs/inventories/billing-multiline-extraction.md` for source dispositions,
limits and required hosted proofs; no Sub adoption is claimed.

Position rebuilds read persisted scalar effects, so freshly flushed ORM decimal
representations cannot change the attestation hash. The existing hash algorithm
and strict comparison with immutable position facts are preserved. Historical
facts that already disagree with their persisted effects still fail closed;
this change neither rewrites them nor supplies a compatibility fallback.


`get_invoice_document_fact` accepts an explicit routed `scope` and frozen
`GetInvoiceDocumentFactV1(scope, invoice_id, fact_version)` request. It returns
`StoredInvoiceDocumentFactV1` with the persisted fact UUID, contract version,
recording instant and typed `InvoiceDocumentFactV1`. Version selection is exact;
a missing version, mismatched route, unsupported contract, malformed evidence
or mismatched presentation digest raises a coded `BillingRuleViolation`.

The query reads only immutable fact-table scalars under `no_autoflush`. Dirty
ORM objects, later credit notes and cancellation cannot replace the requested
historical evidence, and the caller retains transaction control. Every V1 field
must be present, including explicit nulls and empty arrays. Stored decimal text
and currency minor units are decoded exactly, with no current-settings lookup,
coercion, default or rounding. Datetimes retain microsecond precision in both
wall-clock time and UTC offset, including positive/negative subsecond offsets.
The reader accepts the producer's full ISO datetime spelling, plus historical
`Z`, space separators and comma fractions; unsupported or higher-precision
forms fail closed with `billing.document_fact_corrupt` and generic diagnostics.
Digest verification fingerprints the original
stored JSON excluding `presentation_model_digest`, preserving the producer's
historical algorithm and textual representations.

This reader supplies Billing evidence only. The rendering adapter still needs
an explicit provenance mapping and reconciliation between Billing's presentation
digest and Rendering's projection digest. The Billing-owned official artifact
relation remains the existing `RecordDocumentArtifactV1`/reconciler boundary.

## Opening evidence preflight (source candidate)

`preview_opening_account_import` is a pure query over an immutable
`OpeningPreviewRequestV1`. It returns a typed preview and counted blockers;
`admissible` means only that this evidence passed preflight. It creates no
settlement, monetary fact, spendable funding, import permission or activation.
There is no database/network/file access or transaction boundary in the query.

The candidate manifest preserves the complete declared source population,
per-member eligible/excluded/blocking dispositions and exact counts, every
account/currency partition and explicit precision, signed integer minor-unit
lane controls, and immutable cash lots with ordered exact historical
allocations, refunds, reversals and reservations. It binds actual source
installation, repository/schema/snapshot capture coordinates, economic and
recorded cutoffs, source-authority reference and both mapping versions. The
versioned domain-separated fingerprint includes every identity and ordered
piece of provenance using Kernel's existing fingerprint helper. Equal balances
with different provenance are different candidates. Aware timestamps are
normalized to UTC only for fingerprinting, preserving their original contract
values. Structural integer inputs are limited to 4096 bits and are never
coerced or truncated. A hash does not seal or
prove a candidate, and declared snapshot coordinates alone do not establish a
complete trusted source capture.

The first supported selected partition contains only evidenced residual cash;
open AR and all other lane controls must be zero. This restriction is a source
implementation boundary, not a reopening of agreed WHT, VAT or noncash policy.
The controls retain the Sub census lanes (`collectible_receivable`,
`unapplied_customer_credit`, `prepaid_funding_reserved`,
`prepaid_funding_consumed`, `written_off_total`, `refunded_total`,
`adjustment_total`) alongside explicit cash/noncash credit and open AR controls.
Unsupported selected partitions are refused in their entirety. Other declared
partitions remain in the manifest and its fingerprint; selection does not
silently discard population or convert unsupported balances into cash.

For each supported cash lot, confirmed gross minus exact historical allocations,
refunds and reservations must equal its residual, without tolerance,
netting, negative clamps, proportional attribution or balance plugs. The lot
preserves typed confirmation owner/reference/version/digest, evidence kind,
confirmed cash amount/currency/precision, and real consumption references and exact live
`source_system` / `source_settlement_key` mappings. Duplicate cash sources are
checked across the full manifest in the actual installation/source namespace.
Every generic reversal is a counted blocker, including a reversal with a
resolved allocation reference. Any consumption with `reverses_ref` also blocks
admission regardless of its kind; relabeling inverse evidence as an allocation,
refund or reservation cannot admit it. Cash-source returns and inverses that restore
cash require explicit distinct semantics before admission. Reservation releases
and other inverse kinds are also unsupported and refused. Original ordered
evidence remains intact. The Sub census is input evidence and is not funded-cash proof.

A trusted application assembly must inject an `OpeningEvidenceVerifier`. There
is no built-in permissive verifier and no request field that substitutes a
caller boolean, actor permission or digest for trust. The verifier must qualify
complete source binding, cash confirmation and complete historical attribution,
live source namespace mapping, and migration authority for the precise preview
operation, scope, manifest, partition and target. The query checks the returned
binding against the request, including target expected-position fingerprint
and posting watermark. Missing/unsupported verification is a counted blocker;
`OpeningVerificationUnavailable` is the bounded expected failure type.
Programmer failures propagate. The verifier implementation used here must
itself be pure; obtaining authenticated evidence is an assembly responsibility.

The complete cash-lifecycle writer remains deferred until actual proof closure
and accepted predecessor sequencing. Such a writer must atomically claim the
shared live cash-source namespace, recheck current target position/watermark
and migration authority, and establish immutable backing understood by draw,
refund and reversal. This query does not call ordinary settlement acceptance or
invoice issuance and does not invent settlement IDs or repost historical cash
or revenue. No storage, schema, release, import or production switch is enabled
by this source candidate.


### Historical receivables opening (unpublished a8 candidate)

`ImportOpeningAccountV2` and `service.import_opening_account_v2` extend the
cash-only V1 lifecycle to one atomic authenticated AR-plus-cash account
partition. Original documentary total, exact historical discharges, opening
residual, party/tax/FX and collection provenance are sealed in immutable
invoice backing. No rated obligation, new invoice number, native issuance,
new revenue or historical cash acceptance is invented. Unsupported or
fractional-attribution evidence is refused rather than defaulted or clamped.

Current allocation, WHT, non-cash, eligible credit-note and cash-draw commands
use the same native/imported backing resolver and their existing accounting
facts. Opening AR recognition and full unwind use `AccountingFactV5`; ledger-lane
opening-variance facts use the distinct `AccountingFactV6` on effect-free posting groups.
`ReceivableExposureV2` preserves unknown legacy collection provenance without
allowing automated collection. Permanent physical source claims prevent live
and historical WHT/non-cash/credit identities from being spent twice, across
accounts and transaction snapshots; claims survive every inverse.

Use `opening_receivable_queries` for exact immutable V2 receipts, bases,
positions, exposures and V5 accounting facts. Public V1–V4 shapes remain
unchanged. This is source implementation pending independent review, hosted
acceptance and owner approval; it does not publish/adopt a package or switch
production authority. The source inventory records qualifying Sub rules and
the explicit ERP importer exclusions.

### Cash-only opening lifecycle (unpublished a7 candidate)

`ImportOpeningAccountV1` admits verified residual cash into a financially pristine
account/currency through `service.import_opening_account`. The injected
`OpeningImportVerifier` qualifies the exact import operation, full manifest,
source namespace, command digest and target fingerprint/watermark. A preview
attestation, actor label or content hash cannot authorize import.

Shared permanent receipt claims prevent later settlement callbacks from accepting
imported sources again. Existing credit drawing spends ordinary settlements and
opening lots; `ReverseCashCreditDrawV1` reverses a partial or full mixed draw
atomically. Qualified unused refunds and full linked refund corrections have
separate commands. Full import unwind requires fresh migration evidence and zero
net dependent consumption; claims remain occupied. Partial principal changes and
automatic reimport are unsupported.

`opening_queries` returns immutable receipt, lot, effect and V4 accounting facts,
with original digests, structural bindings, remaining room and posting watermark.
V4 distinguishes carried-in backing from new payment or invoice/revenue events;
existing V1–V3 contracts remain unchanged. Exact persistence supports currency
precision zero through six within `Numeric(20,6)`, without rounding.

All writes participate in the caller's transaction. Source acceptance, published
artifact verification, real Sub source-proof adapters, ERP mapping, other opening
lanes and production cutover remain separate gates. This candidate has not been
used to import operational balances.

### Tax-authored invoice evidence

`AcceptRatedObligationV2` and `IssueRatedInvoiceV2` reuse `issue_rated_invoice`.
V2 supplies `tax_snapshots=()` and complete Billing-owned
`InvoiceTaxEvidenceV1` copies of Tax's sealed public determination-set result.
Each wrapper explicitly declares `invoice_tax` or `expected_withholding`.
Invoice tax components sum to rated tax; expected withholding is display-only
and never reduces accounting receivable or supplies discharge proof. Billing
does not derive a base from subtotal or select/recalculate rates. The current
Tax evidence contract is tenant-only and must match the routed tenant.

`get_invoice_document_fact_v2` reads and verifies the exact original V1 or V2
fact. V2 includes ordered `tax_evidence` and the original `expected_withholding`
Money property; current balance remains the existing receivable-position owner.
V1 commands and the V1-only reader retain their original contract. `bi_0012`
adds immutable obligation JSON without rewriting historical evidence and refuses
downgrade when successor evidence exists. Assemblies map public Tax results at
the boundary; Billing imports no Tax implementation or sibling package.

`get_accounting_fact_v1(db, scope=..., fact_id=...)` reads an exact historical
V1 accounting fact and verifies its original payload, posting group and effect
rows. Linked reversals leave the original fact readable. Assemblies can bind
receipts to the original allocation without using mutable current capacity;
this read authorizes no new financial movement.

`get_accounting_fact_v2(db, scope=..., fact_id=...) -> AccountingFactV2` (withholding
accepted/reversed, non-cash discharge) and `get_accounting_fact_v3(...) ->
AccountingFactV3` (non-cash credit) read the stored fact by id, with the same
verification as V1 plus the version's own child rows (withholding discharges or
non-cash effects) against the posting group. They are pure reads over existing
evidence: no table, no migration, no write. The version is part of the lookup, so an
id of any other version, another tenant's id, or an unknown id is `not_found`;
tampered evidence is `accounting_fact_integrity`.


Dependency-aware Tax evidence uses `InvoiceTaxEvidenceV2` with complete public
`TaxDeterminationSetEvidenceV2` results, including original commercial identity,
complete prior references, selected dependency policies and component snapshots.
Each wrapper retains its complete transitive prior results in
`prior_determinations`; these audit results are not charged again. Assemblies must
map evidence from trusted Tax public reads, which verify Tax's stored seals.
Billing checks observable source/signature/currency/scope/reference bindings and
arithmetic consistency, preserves Tax source fingerprints and `rv2:` result seals
as opaque owner evidence, and binds every copied field in its own immutable
original-fact digest and replay identity. The public DTO deliberately omits
hidden Tax storage seal preimages; Billing does not verify those preimages or
select policy, calculate rates, or reconstruct Tax source fingerprints.

`AcceptRatedObligationV3` requires explicit typed `commercial_sources`: the unique
exact set of principal Tax wrapper commercial identities, with no missing or
surplus entries. Empty evidence uses `()`. Each wrapper and its complete prior
lineage retains one original commercial identity and amount. Distinct line
amounts retain distinct original source identities; the assembly supplies the
original line source shared across its Tax purposes. Billing does not translate
its opaque `source_fact_id` namespace into Tax identities. The set is retained in
obligation JSON and original `InvoiceDocumentFactV3`, and participates in both
replay digests. Multiline facts retain the union of their line source identities.
Legacy V1 wrappers/sets reject successor sets/components before persistence;
valid legacy evidence keeps its original format.
`AcceptRatedObligationV3` / `IssueRatedInvoiceV3` write original
`InvoiceDocumentFactV3`; `get_invoice_document_fact_v3` reads V1/V2/V3, while
older readers retain their previous supported versions. `WithholdingTaxEvidenceV2`
binds an exact retained V2 component and lineage to the existing discharge owner.
Expected withholding alone remains presentation evidence and creates no discharge.
Nonempty Tax V2 evidence currently requires tenant scope, matching Tax's public
contract. Empty V3 evidence and legacy facts remain supported in both Billing
planes. V3 uses a versioned array envelope in bi12's existing immutable JSON
column, including for empty evidence; no DDL or historical reinterpretation is
needed. Billing a9 is an unpublished source allocation carried completely by a10;
it is superseded rather than required as an intermediate publication.


## Account terms: cutover order and corrections

Dated, append-only contract terms (`record_account_terms`, `record_default_terms`,
`get_effective_account_terms`).

- Cutover order: record the tenant default and each migrated customer's terms
  BEFORE the flip, with `effective_from` = the flip instant. Once live, a caller
  (Sub-thin) always sends a future `effective_from`, for example the next period
  start.
- Terms cannot be back-dated: `effective_from` earlier than the database recording
  instant is refused (`billing.terms_back_dated`), so a version already in effect can
  never be superseded.
- To correct a not-yet-effective version, record a new version at the same
  `effective_from`. At one `effective_from` only the latest recorded version counts
  and it replaces the earlier one wholly (a term it leaves unset falls back to the
  tenant default, not to the superseded row); both rows stay. Re-recording identical
  terms at that instant is an exact retry and is refused (`billing.terms_version_exists`).


## Receivable control position (R1, unreleased a13)

`get_receivable_control_position_v1(db, *, scope) -> ReceivableControlPositionV1`
sums the latest persisted V2 receivable position of every billing account in
scope, per currency, in exact minor units, so a consuming ledger can tie its
receivables control account to Billing. The public surface of Billing is
`dotmac_billing.__all__` (there is no `public_exports.json` here); the function,
`ReceivableControlPositionV1`, `ReceivableControlCurrencyV1` and
`RECEIVABLE_CONTROL_POSITION_CONTRACT` are exported there.

- **The caller owns the snapshot.** Open a `READ ONLY` + `REPEATABLE READ`
  (`SERIALIZABLE` is also accepted) transaction, read your own ledger and this
  function inside it, and finish the transaction yourself. Anything else is refused
  with `control_position_requires_repeatable_read_read_only`. Billing never begins,
  commits or changes the isolation of your transaction, takes no locks and flushes
  nothing. `snapshot_at` is the database `transaction_timestamp()` (transaction
  start); the snapshot itself is taken at the first statement, at or after it.
- **Tenant plane:** the session's `app.current_tenant` must equal the requested
  scope, otherwise `control_position_tenant_context` (forced row-level security would
  otherwise hide every row and return zeros).
- **Output:** per currency present, `precision`, `accounts` (accounts with a position
  row), the four lane sums (`collectible_receivable_minor`, `available_credit_minor`,
  `available_non_cash_credit_minor`, `prepaid_funding_minor`) and
  `position_fingerprint`. A missing currency means zero. `open_documents` is
  deliberately absent from v1.
- **Refusals, never partial sums:** `control_position_incomplete` (an account has
  posting groups but no V2 row, as with pre-bi_0005 history; version gaps; the V2
  version or watermark is not the account's latest group; currency or precision
  differ; completeness is not `complete`, mode not `authoritative`, authority not
  `internal`), `control_position_precision_conflict`, `control_position_source_owner`
  (a row whose owner is not `dotmac-billing`). Accounts with no posting groups
  contribute nothing.
- **Fingerprint encoding** (per currency; recomputable): sha256 hex of the UTF-8 JSON
  with sorted keys and `,`/`:` separators (ASCII-escaped) of
  `{"contract": "billing.receivable.control_position.v1", "scope": {"kind": "tenant",
  "tenant_id": "<uuid>"} | {"kind": "platform"}, "currency": "NGN", "precision": 2,
  "rows": [["<account uuid>", "NGN", <source_version>, "<state_fingerprint>"], ...]}`
  with `rows` sorted by lowercase account uuid text. Scope, contract and precision are
  included for domain separation. A golden vector is pinned in
  `tests/unit/test_billing_control_position.py`.
- **No per-row re-verification.** Rows are append-only (`refuse_mutation`) and
  envelope-checked at insert; the per-account verified reads remain
  `get_current_receivable_position` and `get_receivable_position_v2`.
- **Tie notes (accountant check).** `collectible_receivable` is the open receivable,
  `available_credit` confirmed cash credit (a customer liability),
  `available_non_cash_credit` unapplied credit notes (contra-receivable) and
  `prepaid_funding` is not written by any main-line writer, so it is 0. Anchor an
  opening reclass amount to the sealed manifest, not to a live read, and tie per
  currency in transaction currency.


## Opening two-person approval is a per-window policy (D-9 / R4b, unreleased a13)

`bi_0019_opening_dual_control` makes the maker-checker approval of the opening
approvals a tenant policy, bound into the immutable opening window at provision:
`OpeningWindowV1.dual_control: "off" | "on"` (last field; default `"off"` for new
windows). The product supplies it as a typed parameter and its provision verifier
attests it (it is inside the provision command digest). The policy governs held
partition admission (`admit_held_opening_account_v2`), variance resolution
(`recognise_opening_variance`, `confirm_opening_variance_evidence`, a governed
primitive's `resolves_variance_ref`) and control-gap resolution, through the database
guards.

- **Widening, stated.** With `"off"` no Approvals decision is required. Every other
  control stays: the trusted verifier re-derivation, sealed hold-list membership, no
  post-seal activity, a disposition ref and digest, a non-empty maker (who is the
  actor), the restricted principal, the evidence reference of a gap resolution and
  the mandatory audit record. A supplied approval is refused, never ignored
  (`opening_hold_approval_not_applicable`, `opening_variance_approval_not_applicable`;
  the database refuses a non-null request id or a non-empty `approver_refs`). No
  Approvals port is consulted. Under `"off"` the audit evidence records
  `dual_control: "off"` and `approval: null`; `approver_refs` is `[]` and
  `approval_request_id` is NULL. A resolved variance's `AccountingFactV6` resolution
  block then carries `approval_request_id: null` and no approvers.
- **Windows provisioned before this migration stay `"on"`.** A stored window without
  the key reads as `"on"` and the guards use `coalesce(..., 'on')`. Under `"on"` the
  behaviour and the stored evidence are unchanged.
- The key is frozen with the rest of the window evidence; the provision guard requires
  exactly `"on"` or `"off"`.
- Commands: `AdmitHeldOpeningAccountV2.approval_request_id` and the variance commands'
  `approval_request_id` are `UUID | None`; `OpeningHoldAdmissionV1.approval` is
  `HeldOpeningHoldApprovalV1 | None` with a new last field `dual_control`.


## Opening-fact admission reader (a19)

`get_opening_fact_admission_v1(db, scope=, request=GetOpeningFactAdmissionV1(...))`
and `list_opening_fact_admissions_v1(...)` are read-only and total over V5
opening facts. They report how the fact was admitted (`pre_seal`, `post_seal`,
`held_release`) from the value STORED on its posting consequence, never recomputed
from time, and check it against the sealed population, the hold admission, the
receipt, the window and the receipt's variances (`variance_ids`, and their V6
`variance_fact_ids`). The answer carries `evidence_digest`
(`opening_fact_admission_evidence_digest`, domain
`OPENING_FACT_ADMISSION_EVIDENCE_DOMAIN`). Any failed check raises a named
`BillingError` (`fact_not_found`, `fact_digest_mismatch`, `fact_version_unsupported`,
`admission_evidence_missing`, `admission_window_mismatch`,
`admission_evidence_conflict`, `admission_unwind`, `admission_evidence_tampered`,
`admission_route_unsupported`); there is no partial answer. The `with_activity_v1`
route is reserved and refused. Tenant plane only.

## Posting consequences (GAP-7 B1, introduced in a17)

Billing states each accounting fact's economic meaning, never an account. In the
fact's own transaction `_post_group` writes one **posting consequence**
(`posting_consequences`, outbox type `billing.posting.consequence.v1`), an
instance of accounting's `accounting.posting.consequence.v1` with `owner =
billing`: role lines (`dotmac_posting_contracts.billing.catalogue_data()`, data) in
signed integer minor units under structural keys (`revenue_class`, `tax_code_id`
else `treatment_code`, `destination` else `source`, `document_issued_on` on tax
lines). Accounting alone maps roles to accounts, chooses the period and applies
the output-tax timing setting; billing always emits both tax roles.

- Dispositions: `post`; `no_posting` (`lines: []`, a stable reason); `opening`
  (clearing-form lines plus an `opening` object; accounting applies
  `opening_items`).
- Settled-tax shares (`posting_tax_positions` / `posting_tax_movements`) are
  billing's own derivation of each document's unsettled and settled tax (the ERP v2
  cash-basis release formula, re-homed in `posting_vat`). They repair and correct
  nothing and need no backfill; facts before this release have no consequence
  (design 5.6: everything earlier is opening).
- On a credit void, the development version nets any closeout previously
  restored by deallocation. An adjusted consequence keeps `reverses` and sets
  `exact_negation` to false. Its explicit lines carry the residual tax change.
  Reversing a deallocation restores the closeout only while its credit still
  reduces the document balance. Unaffected reversals retain exact negation.
- **Known cash-basis timing limitation.** If a credit closes a document, a
  deallocation reopens it, a new allocation pays the full remaining balance
  and the credit is then voided, the new allocation has already released all
  remaining tax. For a 120 invoice with 20 tax, a payment of 90 and a credit
  of 30 including 1 tax, this leaves 1 deferred instead of the proportional 5.
  Review these cases before relying on intermediate settlement totals.
- `AcceptSettlementV2` adds `cash_destination_ref`; V1 is unchanged.
- `unprojected_fact_ids` is a read-only completeness check.
- The pin of accounting's published schema digest lives only in `posting_pin`
  (final `7b7c31ba...`); `tests/test_billing_posting_conformance.py` is its consumer
  and its kit-backed tests run against accounting's kit (on main with #1225).
- The restricted opening principal needs `SELECT, INSERT ON
  mod_billing.posting_consequences` (tenant plane) in addition to the bi_0009
  closure, granted by product provisioning before the upgrade (bi_0022 issues no
  grant). Its paths touch no other new table.
- `summarize_opening_seal(db, scope, *, window_ref)` is billing's read-only seal
  summary (`OpeningSealSummaryV1`; `None` while unsealed or for another window): `pre_seal` consequences of the
  window in `sequence` order chained with `summary_chain_digest`, plus the seal's
  held partitions as ascending unique text. It structurally satisfies accounting's
  `OpeningSealSummaryLike`; no import either way, and the source-port binding is the
  composition's.
- An opening message carries `{window_ref, admission}`: `pre_seal`, `post_seal`, or
  `held_release` (only the hold-admission command, for a partition the seal lists
  as held). Post-seal unwinds and inverses stay `post_seal`: a real Finance
  decision.
- The platform plane writes no consequence (the intake scope is a tenant).

## Final release and adoption gates

The final serial publication train is Payroll a2 → Tax a7 → Billing a10.
Tax a6 and Billing a9 are unpublished source allocations superseded by a7 and
a10 respectively; their complete source changes remain included in those final
successors. The historical allocations are retained, not published as prerequisites.
This source documentation establishes no artifact publication or consumer adoption.

Full hosted CI must qualify the final head and current base. Migration acceptance
must exercise the direct published Tax a4 / tx_0003 → head path through tx_0004
and tx_0005, and published Billing a8 / bi11 → bi12 on both declared planes.
Published Tax a4 and Billing bi1–bi11 migration bytes remain immutable; the
existing bi12 source is preserved without a new DDL edit. V1/V2/V3 invoice and
withholding evidence must retain exact historical decoding and replay compatibility.
Old Tax policy writers require a maintenance fence before tx_0004; schema/API
compatibility does not establish old-binary write compatibility. Restore or
forward-recovery procedures must be rehearsed before any production authority
change; populated-state downgrade refusal is not a rollback plan.

Each final distribution still requires its separate verified published artifact,
install-back verification, peeled tag and truthful release record under the
release captain's freeze. Only then may consumers exact-pin those artifacts,
regenerate locks and migration heads, and pass full hosted CI. Immutable-digest
staging acceptance on Seabone remains required before any separately authorized
production authority change. These gates activate no policy or writer. The native
accepted-proof capability remains bounded to one pristine invoice proof lane;
this release train does not complete the broader legacy billing cutover.
