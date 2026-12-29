# dotmac-workforce

Owns workforce teams, skills, memberships, worker skill evidence, shifts,
availability, capacity, and dispatch decisions. People owns employment and
identity; payroll/leave/attendance consequences, inbox presence, work-order
lifecycle, and route execution remain outside. The tenant-only `wf` lineage
owns `mod_workforce`.

## Assignment rules

One rule engine serves any subject kind the application declares
(`register_subject_kinds`): its facts, and which roles hold one person. Rules,
conditions and values are data; nothing here names a ticket or a project.
`assignment.preview_rules` shows what the rules would do and saves nothing.

Where the engine differs from Sub's present code is listed, with today's saved
output beside the new result and the reason, in
`tests/cases/wanted_differences.json`. Anything else that differs is a fault.

### Conditions

A rule holds a list of `{"field_key", "operator", "value"}`; all must match, an
empty list matches everything. Subject kinds declare typed `Fact`s
(`string`, `enum`, `uuid`, `category`, `place`); the application sends the whole
place or category path (nearest first), so "this place and everything under it"
is an ordinary `in`. A missing value matches only `is_empty`; a value of the
wrong kind judges `invalid` and never stops a save. Every condition is traced.
Converting Sub's old rule words into conditions belongs to the move tool.

The place path a decision stores (the facts as sent) goes no finer than state and
local government area: the sender limits it to those levels, and the module
keeps what it is given.

### Moving rules from Sub (requirement for the move tool)

The move tool turns Sub's rules (`match_config`) into explicit rules. It must
**list every rule it splits or drops, so staff see it, and never do either
silently**. That covers at least:

- a rule that serves both tickets and projects but has a condition for only one
  of them: it is split into one rule per kind;
- a pooled (round robin or least loaded) rule for projects: Sub ignores it, so
  it is dropped;
- the direct site-coordinator target on a ticket rule: Sub does not support it
  for tickets, so it is dropped;
- a rule that can never match (for example a source condition on projects);
- a team member whose reference is not a person id: it is named in the decision
  trace with the reason (`unusable_member:<reference>:not_a_person_id`) and
  cannot be chosen until corrected.

The listing carries the rule name, what was done and why.

### Transactions

Decide **one subject per transaction**, in bulk too. Two requests that take
turns from rules in opposite order inside one long transaction can wait on each
other. The engine locks turn rows in rule-id order inside a request, which keeps
a single request safe; a bulk run must commit between subjects.

The module never guesses who has left: `WorkforceCandidates(left=...)` takes the
application's answer; without one nobody counts as left.
