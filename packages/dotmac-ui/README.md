# dotmac-ui

The DotMac shared UI design system: **semantic design tokens**, **compiled
self-hosted assets**, an **accessibility contract**, and a deliberately small
Jinja component library shipped as inert package data. Later adoption-led
slices add layouts and navigation primitives that ADR-0006 § 2 assigns here.

- **Public API + stability policy:** `COMPATIBILITY.md` (authoritative manifest:
  `dotmac_ui.__init__`).
- **Release notes:** `CHANGELOG.md`.
- **The decision that governs it:** `docs/adr/0006-white-label-product-foundation.md`
  — § 1 (module/theme/brand/facet, and the two version axes), § 2 (package
  ownership and the one-way dependency), § 5 (the extraction rule), and rulings
  D3 (toolchain-agnostic to consumers) and D5 (narrow consumer boundary).

## What it is, in one paragraph

A vocabulary of 192 role-named CSS custom properties (`--dmui-surface-primary`,
`--dmui-action-destructive-hover`, `--dmui-status-warning-foreground`), compiled
into one plain stylesheet that any product can link. Each colour also publishes a
channel form (`--dmui-color-brand-500-rgb: 59 130 246`) so opacity modifiers like
`bg-brand-500/50` work — see COMPATIBILITY.md. It has **no dependencies**,
reads no database, mounts no route, and imports no kernel — so a product adopts
the design system without adopting anything else.

## Using it

```python
import dotmac_ui

dotmac_ui.static_dir()      # serve this directory from your static mount
dotmac_ui.stylesheet_url()  # -> "/static/dotmac-ui/dotmac-ui-1.css?v=<digest>"
```

Then one `<link rel="stylesheet">` at that URL, after your own stylesheet, and
author against `var(--dmui-*)`.

To consume the inert component data, add `dotmac_ui.template_dir()` to the
host's Jinja loader and import from the namespaced path:

```jinja
{% from "dotmac_ui/components/empty_state.html" import empty_state %}
{{ empty_state(
    title="No invoices",
    message="Create one to begin billing this customer.",
    action_label="New invoice",
    action_url="/invoices/new",
) }}
```

Jinja remains the host's dependency; installing `dotmac-ui` does not install a
template engine.

For a main record list, load `dotmac_ui.table_columns_url()` as a deferred
script and give the picker and table the same stable key. The host supplies an
explicit catalog of approved fields and the corresponding header and row cells
in catalog order. Include fields outside the initial five business fields:

```jinja
{% from "dotmac_ui/components/table_column_picker.html" import table_column_picker %}
{{ table_column_picker("customer-invoices", columns=[
  {"key": "number", "label": "Invoice", "defaultVisible": true},
  {"key": "amount", "label": "Amount", "defaultVisible": true},
  {"key": "due", "label": "Due date"},
  {"key": "actions", "label": "Actions", "kind": "actions"},
]) }}
<table data-dmui-table="customer-invoices">
  <thead><tr><th data-dmui-column="number">Invoice</th>
    <th data-dmui-column="amount">Amount</th>
    <th data-dmui-column="due" hidden>Due date</th>
    <th data-dmui-column="actions">Actions</th></tr></thead>
  <tbody>...matching cells in the same order, including hidden due cells...</tbody>
</table>
```

The host filters the catalog and row values by its permissions before rendering.
The picker never requests arbitrary database columns. `selection` and `actions`
are fixed `kind` values, always shown, and excluded from the five business field
default. The user can reveal further approved fields and reorder fields with
keyboard focusable Move up/Move down buttons. The stored ordered key list keeps
visibility and order across navigation and HTMX swaps. The host owns querying,
filtering, pagination, and authorization.

The provider-neutral map frame is also inert template data:

```jinja
{% from "dotmac_ui/components/map_frame.html" import map_frame %}
{{ map_frame(
    canvas_id="operations-map",
    label="Operations map",
    state="loading",
    status_title="Loading map",
    status_message="Locations are being prepared.",
) }}
```

The host mounts its map runtime into the canvas and owns providers, tiles,
coordinates, layers, endpoints, polling and domain behavior. The package owns
only the frame and generic view-state presentation. This unreleased contract is
audit-complete but intentionally has no product adopter yet.

Dashboard surfaces use the same host-owned behavior boundary:

```jinja
{% from "dotmac_ui/components/metric_card.html" import metric_card %}
{% from "dotmac_ui/components/dashboard_line_chart.html" import dashboard_line_chart %}

{{ metric_card(
    label="Customers",
    value=customer_total,
    primary_detail=active_customer_label,
    secondary_detail=new_customer_label,
    href="/admin/customers",
    tone="positive",
) }}

{{ dashboard_line_chart(
    title="Tickets Performance",
    description="SLA health by service team",
    series=ticket_series,
    range_label=date_range,
    filter_label="Service team",
    filter_name="service_team",
    filter_options=service_team_options,
) }}
```

The host calculates every value and SVG path, applies permissions, handles
filters and dismissal, and decides which routes are allowed. The package owns
responsive, light/dark adaptive presentation and stable enhancement hooks only.

**There is no build step for consumers.** No Tailwind, no PostCSS, no bundler,
no npm, and no requirement to match a Tailwind major — ERP's v3.4 and the
starter's v4 consume the identical file. See COMPATIBILITY.md § "The
compiled-asset boundary" for the worked ERP-on-v3 path.

The reference assembly's package integration is declared in `app/assembly.py`:
its static and template roots, compiled stylesheet, and the assembly-owned
runtime brand projection that loads after the package defaults.

## Developing it

The token vocabulary in `src/dotmac_ui/tokens.py` is the source of truth; the
stylesheet is generated from it and **committed**.

```
make ui-build   # regenerate the assets (commit the result)
make ui-check   # fail if the committed assets are stale — wired into `make check`
```

Tests live with the reference assembly: `tests/unit/test_dotmac_ui_tokens.py`,
`tests/unit/test_dotmac_ui_a11y.py`, `tests/unit/test_dotmac_ui_consumer.py`,
and the boundary guard `tests/architecture/test_ui_public_surface.py`.
