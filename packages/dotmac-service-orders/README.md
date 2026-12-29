# dotmac-service-orders (retired, 28 December 2026)

**Retired: no app composes it** (the owner's word, 28 December; a left-over
record). The package, its tables, their rows and its upgrade steps stay; no step
drops or rewrites anything. Don't compose it again without his word. What
follows is the dated record of the module.

Owns the **service-delivery order** — the thing that stands between a sold
commercial order and a service a customer can actually use — and the
**activation-readiness decision** made about it.

It owns one decision: *may this order activate now, and on the strength of
which facts?* It does not own the commercial order (`dotmac-orders`), the saga
that drives delivery (`dotmac-fulfillment`), the field work (`dotmac-work-orders`),
or the realized service and its lifecycle (`dotmac-services`).

Readiness is decided from **normalized observations the caller supplies**, never
from reaching into another owner's tables. The caller turns whatever its own
owners report into typed `ReadinessCheck` values; this module decides from them
and keeps the decision and its evidence append-only.

The tenant-only `so` lineage owns `mod_serviceorders`.

## Service location

Install, reconnect and change orders are opened through
`open_service_order_v2`, which requires an opaque `service_location_ref`. The
module holds the token and nothing it resolves to: no address text, no
coordinates, no qualification evidence. The composing product keeps those, and
verifies a qualification warrant before it promotes a location. V1
(`open_service_order`) is unchanged for every other order type.

## A database that had the module

The upgrade finds `so_0002` and changes nothing of it. A kernel that records
modules taken out of an application's list (`module_states`) refuses the next
upgrade and the start only for a database that such a kernel had upgraded while
the module was still listed. For that database, stop the servers and run once,
with `MIGRATION_DATABASE_URL` (the upgrade login) and `MODULE_COUNTER_URL` (the
counting login) set:

```
python -m dotmac_kernel.removal service_orders --apply --by NAME
```

`NAME` is the person doing it. No row is deleted.
