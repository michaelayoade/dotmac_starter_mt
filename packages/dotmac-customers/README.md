# dotmac-customers

`dotmac-customers` owns tenant customer account identity, the narrow customer
profile, and typed references to Party identities owned elsewhere.

It does not own authentication, contact reachability, addresses, qualification,
offers, prices, subscriptions, service lifecycle, billing, or network state.
The `cu` lineage owns `mod_customers`; every service requires `TenantScope` and
flushes inside the caller's transaction.

## Staff screens

The `staff` surface (facet `staff_admin`) draws the customer list, a customer's
page, and the open, edit and status forms, from the shared `dotmac-ui`
components. Routes: `GET /customers`, `GET|POST /customers/new`,
`GET /customers/{id}`, `GET|POST /customers/{id}/edit`,
`POST /customers/{id}/status`. Permissions: `customers.read` (agent,
supervisor, admin) and `customers.manage` (supervisor, admin). Every change goes
through `commands`, which writes one audit entry in the same savepoint and none
when nothing changed.

The host supplies, once at start, `CustomerPorts(entities, next_number,
relations, contacts)` through `install_customer_ports`: the record kinds and
their addresses, the next account number, the relations a customer has with
other modules, and (optional) reachability. This module draws no phone, address
or money figure of its own; a value it cannot say is a `StateValue`.

`open_person_account` creates the person through the kernel's
`identity_admin.create_person` and the account through
`ensure_party_account_holder`; the host binds the identity-admin, audit and
party-person prerequisites in its migration bindings.
