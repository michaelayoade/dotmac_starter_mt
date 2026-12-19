# Changelog — dotmac-people

## 0.1.0a3 — UNRELEASED

### Added

- Adds the `grades` and `locations` tenant tables (migration
  `pe_0002_grades_locations`) with forced row-level security, the module's
  tenant policy and `SELECT, INSERT, UPDATE` grants only: neither table can be
  deleted from by the request role. Nothing is granted to PUBLIC.
- Adds optional `grade_id` and `location_id` to `employees`, each a composite
  `(tenant_id, ...)` foreign key, so an employee can only point to a grade or
  location of the same tenant. Both start empty; existing rows are unchanged.
- Adds typed commands and reads: `create_grade`, `revise_grade`,
  `set_grade_active`, `get_grade`, `list_grades`, `create_location`,
  `revise_location`, `set_location_active`, `get_location`, `list_locations`,
  `set_employee_grade` and `set_employee_location` (which lock the employee row
  and share-lock the chosen entry, and return the old and new ids for the
  caller's audit). `CreateEmployee` gains two optional fields; existing callers
  are unchanged.
- A work location may hold an optional boundary (circle or polygon) as plain
  data, in positioning's shape words and `[latitude, longitude]` order. People is
  the only writer of that boundary; evaluating a position against it stays with
  positioning.

### Privacy

- A `REMOTE` or kind-less location may be someone's home. `list_locations`
  returns no address, position or boundary for it, only `details_withheld`;
  `get_location` returns them and its caller must check permission first.
- An employee's grade hints at pay level; it is read under the same access as
  the employee.

### Boundary

- Payroll will own the minimum and maximum salary of a grade, keyed by the
  grade's id (ruling of 2026-12-19). People never stores them.
- The package contract changes: grades and work locations are now owned here;
  compensation stays excluded, and "physical locations" is replaced by
  "warehouses, network sites, and evaluation of positions against a boundary".

### Adoption note

- A consumer's importer that carries same-named columns by itself will carry
  `grade_id` by name. Moving its pin to a3 and mapping grades must therefore be
  one change in that consumer; otherwise employees with a grade fail the foreign
  key.
- `list_grades` and `list_locations` return tuples with no total count.
- `ReviseLocation` has no defaults: fill an edit form from `get_location`, never
  from a list item.

### Compatibility

- Requires the same `dotmac-kernel>=0.1.0a98` floor as a2: no new kernel symbol
  is used.
- Downgrade of `pe_0002` refuses while either table has a row or any employee
  uses either column.

## 0.1.0a2 — 2026-08-28

### Added

- Adds the first cutover-sized public surface: immutable Employment Type
  records, tenant-scoped search and exact-code query/page reads, typed
  create/revise/lifecycle commands, active-reference validation, and
  source-ID-preserving reconcile.
- Namespaces the complete normalized Employment Type decision-state
  fingerprint (code, name, description and active state) as `et1`, with
  length-prefixed typed fields, tenant and record identity, and an explicit
  absence encoding. Creation/update provenance is preserved and compared
  separately rather than folded into the semantic decision digest.
- Carries the owning tenant UUID on every immutable record so an assembly
  projector can refuse a record from another scope before writing a local
  compatibility table.
- Preserves timezone-aware source creation and update instants during
  reconciliation; a legacy null update instant deterministically adopts the
  source creation instant because the owned table requires both timestamps.

### Compatibility

- Keeps a1's `create_employment_type(CreateCatalogEntry)` ORM-returning entry
  point as a compatibility adapter over the same internal create decision.
- Adds no table or migration: a2 changes the typed public contract over the
  existing `mod_people.employment_types` owner.
- Uses the kernel's public engine-free transaction surface and therefore
  requires `dotmac-kernel>=0.1.0a98`; consuming applications retain ownership
  of engines, sessions, and the outer transaction.

## 0.1.0a1 — 2026-08-18

### Added

- Extracts ERP's employment lifecycle, organization catalogues, position tree,
  temporal assignments, and date-aware vacancy-routing behavior behind a
  kernel Party identity reference.
- Creates six directly tenant-scoped tables with composite identity, composite
  internal foreign keys, forced row-level security, and tenant-role grants in
  the root module migration.
- Enforces primary assignment interval exclusion in PostgreSQL rather than
  inheriting ERP's open-ended-only partial indexes.

### Deliberate exclusions

- No duplicate person/contact record, manager cache, department-head employee
  pointer, persisted vacancy cache, payroll/compensation field, delivery side
  effect, credential, or product-specific integration.
