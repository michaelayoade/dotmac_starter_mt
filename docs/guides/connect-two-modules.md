# How to connect two modules

One module **asks**, the other **gives**. The connection is on a manifest and is read at the moment it is needed, from the modules that run. No list filled at import, no own "is it installed" check.

| Form | Use it when | Imports |
|---|---|---|
| **Partner** `<asker>_partner.py` in the giver | the giver answers from its own tables with plain values | nothing of the asker (`works_with`) |
| **Link** one file with `joins=(...)` in one module of the pair | it needs both sides' code | the joined modules |

**Partner** (integration gives rates to fx_policy):

```python
# fx_policy manifest (asks)
ExtensionPoint("fx_policy.rate_feed", Partner, single=True, absent=Absence.LEFT_OUT)
# integration manifest (gives); works_with=("fx_policy",)
Contribution("fx_policy.rate_feed", Partner("integration", fetch_rates))
# where needed
fetch = partner("fx_policy.rate_feed")      # None when nobody gives
```

`absent`: `REFUSED` (money, access, sending outside: the call raises), `STILL_ASKED` (a guard: asked also while its giver is switched off), `LEFT_OUT` (information: show nothing, never zero or "no"). `required=True` stops the start without a giver.

**Link** (made-up `sales` and `billing`):

```python
# sales manifest
links=(LinkRef("dotmac_sales.billing_link:module", ("sales", "billing")),)
# dotmac_sales/billing_link.py
module = ModuleManifest(code="sales_billing", version="1.0.0",
    joins=("sales", "billing"), job_package="dotmac_sales",
    effects=("moves_money",), switch=BILL_ON_ACCEPT,  # yes/no, default False
    followers=(Follower("action", bill_it),), contributions=(...))
```

A link has no tables. `effects` is `"none"` or `sends_outside`, `gives_access`, `moves_money`; with one, `switch` (a registered yes/no setting, default off; on only for a link with `replaces=`, naming what worked before, listed in `tests/unit/test_links_on_at_start.py`) is required and **the kernel holds back** the link's followers, event handlers and jobs while it is off or unreadable for the organisation. Each follower, handler, job and task says `even_off=True` (it takes back or ends, so it runs while off) or `held_because="..."`. Not held: an answer at a point. The switch is read when work runs, not when the event happened; a queued task checks when it starts, and one that sends or opens something asks `link_on` itself. A link that moves money: its owner lists what was missed, never replays it. An answer at a point doesn't know the organisation: ask `link_on(db, tenant_id, "sales_billing")` there. `Follower.on`: `action`, `after_flush`, `before_commit`, `after_rollback`, or `module.signal` (the owner calls `followers(...)`).

## A new application

It lists its modules and holds its own records; it copies nothing out of `app/example/assembly.py`.

1. List the modules (`ModuleRegistry`); links load by themselves when all their modules are listed.
2. Own records are a manifest in the app (no new package). It gives to a point with `Contribution`, as a module does; recurring rent is a `ChargeSource` at money_flows' point `money_flows.charge_sources`.
3. A connection still wired in `app/example/assembly.py` (an `install()` or `bind_*`) is moved by its owner first, never copied. Write down what is missing.
4. Proof: it starts with only its modules, and with each optional one off; the import check gives nothing for them; no shared package was changed.

## Moving a file out of an app

1. Commit the move alone, unchanged. 2. Commit the change to the point; remove the `bind_*`/`install()` call.
3. Partner or link? Pick by what it imports. 4. Say `absent`. 5. Test: giver off gives nothing, on again gives it back.
6. Stored names saying "example" are renamed now. 7. Money: same figures on filled data before and after, and a money reading.
8. `python -I scripts/import_rule.py --base <start>` says no new breach. The check can't see tables named in SQL, modules named as text, or the application's own wiring.
