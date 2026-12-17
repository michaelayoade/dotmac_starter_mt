# Table controls: product inventory and extraction decision

Reviewed at `dotmac_sub:f7339e0539af4b6e9a4dd4d98ddada51e90d2654` and
`dotmac_starter_mt:5010ee9f7d9351cd3ff024925291db7cfdf64be9`.

| Source | Existing behavior | Decision |
| --- | --- | --- |
| Sub `templates/components/data/data_grid.html` | A picker hides DOM columns and stores a selection in browser local storage. Search, sorting and pagination are embedded in the same macro. | Extract only the product neutral picker behavior. Keep query construction and list URLs in each product. |
| Sub `app/services/table_config.py`, `app/models/table_column_config.py`, `app/api/tables.py` | A separate registry and database preference path exists for two legacy table keys. Its user foreign key points to `subscribers.id`; it is not the active admin grid's preference path. | Do not port this model or its routes to a shared package. A later durable preference adapter needs an authenticated user identity in its host. |
| Sub `tests/test_table_config_services.py` and `tests/test_customer_list_ui_contract.py` | Cover legacy configuration and one product list. | Preserve the allowed-column and query-boundary ideas in product tests; do not lift ORM or URL vocabulary into `dotmac-ui`. |
| Starter `components/table_macros.html`, `dotmac_kernel.query.pagination_context` | Pagination presentation and page math are shared, but several lists still render their own controls. No picker exists. | Use one picker component and one explicit five-column default. Page-based staff lists use `table_page_navigation`; offset-based consumers keep `table_pagination`. Existing list queries stay owned by their hosts. |

The published UI contract uses a stable table key and an explicit catalog of
permission-approved business fields supplied by each host list. Headers and row
cells for the full catalog are rendered by the host, including optional fields
outside the initial five business fields. Selection and genuine row actions are
fixed columns and do not consume that default. The picker saves an ordered list
of visible field keys and restores both visibility and order. Old header-derived
picker calls require a `columns=` catalog to activate; they remain renderable
for migration. The selection is immediately cached in the browser and scoped by
tenant, authenticated Party, and table key where available. The starter staff
portal also saves it in its existing tenant-scoped store. It is presentation
state and does not claim to reduce database projections.
The host retains search, filters, ordering, server pagination, and lazy loading.
The Sub cutover must measure those queries separately, especially hidden detail
tabs and the financial ledger.

For the Sub adoption, each list owner should use one bounded page query plus a
count, preserve search/filter/sort state in pagination URLs, and resolve the
column selection before choosing any optional projection. A hidden detail tab
should request its first page when activated. These are host responsibilities;
the picker itself never loads records. The starter's page-based Parties, Audit,
Suppressions, Receipts, Access Users, and Template Studio lists now share
`table_page_navigation`, which preserves active URL filters and renders real
links with optional htmx swaps. Template Studio's previously unbounded read now
counts and fetches a server-side page; Receipts exposes older records through
bounded pages. Audit and Template Studio gained search and filter inputs.
Configuration tables whose rows are bounded by a registry or per-entity limit
no longer carry the picker; their owners keep the row bounds. Offset-based
hosts can continue to use `dotmac_kernel.query.pagination_context` and `table_pagination`.

## Durable staff preference adapter

The staff portal uses the kernel's authenticated Party and tenant identities to
store one column selection per `(tenant_id, party_id, table_key)`. Sub's
`TableColumnConfig` supplies the product-first preference semantics, but its
subscriber foreign key, per-column rows, dormant registry and HTTP exceptions
are product specific. The starter auth feature stores a bounded list of opaque
column keys, validates its shape, and uses the standard tenant RLS boundary.
The UI intersects saved keys with the host's current approved catalog and
preserves their order. This store does not create dynamic SQL or authorize a
column. Platform operators have a
different identity model; their tables remain browser local in this slice.
The host exposes the authenticated read/write endpoint and passes its URL into
the inert UI component. Sub will need to adopt the service or supply its own
compatible endpoint during its separately authorized cutover.

The starter is the reference consumer. Sub is a candidate adopter; until its
cutover, this slice is audit complete rather than reuse proven. No Sub source is
edited by the starter change.

The reference picker remains on Parties, Audit, Suppressions, Access Users, and
Template Studio main lists. The receipt lookup, small role/flag registries,
grant detail, import/history/configuration tables, timer administration, and
platform configuration tables no longer carry it. Sub must supply a catalog and
row values per main list after checking its permissions; Starter cannot define
Sub's fields or query projections.
