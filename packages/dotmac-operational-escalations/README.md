# dotmac-operational-escalations

Owns **whether an operational escalation should exist, under which terms, and
who answered it** — across tickets, outages and staffed inboxes alike.

A policy is a stable identity plus **immutable versions**; an escalation binds
the exact version it was raised under, so it stays auditable after the policy
moves on. Cooldown is enforced as a refusal to raise, because whether an
escalation should exist is this module's decision.

It does not deliver anything. `dotmac-durable-timers` provides the scheduling
the intervals imply, and Messaging/Integrator performs delivery and owns its
outcomes — the source kept deliveries beside the policy, which made the
escalation owner the delivery owner too.

The tenant-only `oe` lineage owns `mod_escalations`.

## Delivery runs

`due_to_send` is a cursor read over (`send_after`, id). The module records no
"sent", so every delivery run starts the cursor from the beginning (no `after`)
and pages on from the last row it saw. What was already delivered is told apart
by the deliverer's own record, never by this module.

**Delivery rule (as today):** one send per subject, level, channel and recipient, whatever the trigger. The deliverer keys its record on those four, not on the escalation id, so two triggers on one subject at one level do not send twice. The cooldown of a policy is a refusal to raise, not a sending rule; imports from Sub set it to 0 because nothing in Sub uses it.

## Any trigger, unknown minimum

A policy with no trigger applies to every trigger (like an empty subject type). The escalation keeps the event's own trigger, and one alert stays open per policy, subject and trigger; the cooldown runs per policy, subject and trigger too. An imported policy whose minimum severity is not in the tenant's order is kept as it is: any event that carries a severity passes, as today. `import_policy_notes` lists such versions (ids only) for staff. Saving a new policy with an unknown word is still refused.
