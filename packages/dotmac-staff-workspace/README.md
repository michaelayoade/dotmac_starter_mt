# dotmac-staff-workspace

The staff side of an application, in one module (`staff_workspace`). The package
is **stateless**: it owns no table, schema or migration lineage.

| Part | What it serves |
|---|---|
| (top level) | landing page, menu, search, Quick View and lists |
| `signin` | the only staff sign-in: login page, sign-out, and the `/auth` JSON API |
| `access` | users, roles, grants and leaver revoke: `/admin/access` and `/access-admin` |

Screens, permissions, settings, audit actions and the event type are declared by
the one manifest. The `access_admin.*` and `staff_auth.*` codes are stored values
and keep their names.

## An app with its own people

Such an app composes `pages_module` in place of `module`: the landing page,
search, Quick View and lists, with no identity provider, sign-in or user
administration. It is the same module in part (same code, rights, words and
saved column choices), so the two are never composed together. What it mounts:

1. `ProductAssemblySpec.person_source`, `list_page_handler` and, if a module
   declares records, `record_page_handler`.
2. `attach_modules`, then `install_workspace` on the composed modules app. Home,
   search and Quick View cannot work without it.
3. Only then `install_app_page`, if the app draws its own menu around the pages;
   it refuses to start the other way round.

Home and search are drawn in Starter's frame, not the app's menu, even with
`install_app_page`: an app that keeps its own menu links to its lists and
records, not to these two.

## A list declared from its data

`dotmac_kernel.list_of.list_of` makes the list, its column catalogue and its
reader from a `query_dataset` declaration; the module adds only what is shown,
what it sorts by and where a row leads:

```python
PLANS = list_of(
    PLAN_DATA,  # query_dataset(code="catalog.plans", ...)
    title=LocalizedText("catalog.plans", "Plans"),
    route="plans",
    columns=("name", "status", "price"),  # the first names a row
    sortable=("price",),
    link="/admin/catalog/offers/{id}",
    filters=("status",),
    export_permission="catalog.plans.export",
)
# manifest: datasets=(PLAN_DATA,), column_catalogues=(PLANS.catalogue,),
#           lists=(PLANS.spec,); the page is one `list_slot`.
```

Every field named needs a `label_id`. A column whose field asks for a right is
left out for a person without it, on the page and in the file.

## Sign-in

A password, and the second step (authenticator and recovery codes, remembered
devices) for whoever must use it: a role's own rule, or a sensitive right
(`dotmac_kernel.second_factor`). The limit to made-up data on the local machine,
written before the second step was built, stands until the owner lifts it. The
assembly names the `signin` surface's three routes as the staff
facet's `entry_routes`, `login_route` and `logout_route`, lists
`rate_limit_startup_check()`, declares `ANONYMOUS_RATE_LIMIT_ROUTES` for
`POST <facet>/login`, `POST /auth/login` and `POST /auth/register`, and owns the cookie policy. Unless
`ENVIRONMENT` states development or test, the app does not start without them. Self-registration through the
API is closed unless the tenant's `auth.registration_policy` is `open`. The page
and `POST /auth/login` share one attempt limit per account. The API sign-in
writes no audit row.

## Access

- **Create** goes through `CredentialLifecycle.provision`. No password material
  is accepted, returned, logged or audited; a durable recovery intent
  (`access_admin.recovery_requested.v1`, refs only) is enqueued.
- **Leaver revoke** removes every grant and revokes every session of a person in
  one transaction, with one audit event per grant plus a summary.
- **Roles** declared in code (`PermissionSpec.default_roles`) are read-only, and
  a tenant role may not take a code role's slug.
  `POST /access-admin/roles/composition-check` refuses an undeclared permission.
- **Grants and revokes** are audited and carry separation-of-duties warnings from
  pairs registered with `register_sod_pairs`. Warnings never block.
