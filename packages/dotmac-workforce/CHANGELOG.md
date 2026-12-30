# Changelog — dotmac-workforce

## Record buttons take the id they are handed (unreleased, not tested)

- D-1907: these ended in an error at every press: confirm and decline a proposed skill. No check, right or amount changes.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _skill, _still_here,
  _tell, withdrawn. In a company ahead of world time, between midnight and one
  o'clock: a date of today is taken where it was refused as later than today
  (wider), and what ended yesterday counts as ended (narrower). Stored moments
  and days already stored stay as they are.

## Asked without the table (unreleased, not tested)

- `teams_seen`: the teams by named columns.

## Who is available no longer says why somebody is away (unreleased, not tested)

- D-1634: the source of an availability, which could name a suspension, is on
  no page, list or history; "Said by" says "Said here" or "From the staff
  records". An end still open says "not known yet".

## An answer shown first can be confirmed (unreleased, not tested)

- D-1475: "Try it" can be pressed without an error.

## Unreleased

- A choice says who was passed over and why; a rule naming people and no team
  records it too (not tested).

- Assignment rules have their page: New, Change, conditions, Stop and Use
  again, Rules on or off, Try it, and what each rule chose. A one-person rule
  passes over somebody who is away. Rules stay off until switched on (not
  tested).

- A recorded absence stops dispatch; a source can withdraw its windows (not tested).

## 0.1.0a1 — 2026-08-20

- A team, and who of it is on duty, can be sent a message (not tested).

- Adjudicates Sub dispatch/capacity with ERP skills and scheduling behavior.
- Treats CRM workforce synchronization as retirement evidence.
- Creates seven directly tenant-scoped, forced-RLS tables.

## Unreleased (wf_0002)

- One assignment-rule engine for any declared subject kind: rules as data
  (declared facts, strategies team_only, direct, round_robin, least_loaded),
  availability and weight, limits, tested-without-saving, recorded decisions.
- Teams gain a lead, auto-assign flag and version; members gain role,
  availability, weight and a leaving date.
- Five new forced-row-security tables; decisions are append-only.
- Conditions in the shared list form (`dotmac_workforce.conditions`, standard
  library only): typed `Fact` declarations, six operators, checks and refusal
  codes on save, a result per condition in the trace. Decisions keep the facts
  as sent and a copy of every rule that acted. Fact names: priority, category,
  project_type, channel, status, team, tags, place. Converting Sub's old
  rules belongs to the move tool.
