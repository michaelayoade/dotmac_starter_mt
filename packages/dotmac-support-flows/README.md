# dotmac-support-flows

The support journey wired once: ticketing, response obligations, operational
escalations, surveys and workforce composed in one fixed order. It owns one
table (`flow_faults`, what waits to be tried again) and is installed only by an
application. `dotmac_support_flows.standard.install()` wires it for an app that
keeps people and events in the kernel; it uses no assignment rules.

## One save, one order

`TicketFlow` is the one ticketing observer. Inside ticketing's own save it:

1. locks the ticket's clock rows (a new ticket has none; the statement still
   runs, so the order is one order),
2. lets the assignment rules decide (only on a new ticket or a changed fact
   the rules asked for; a rule's own change is not judged again),
3. starts, stops, resumes, finishes, retargets or cancels clocks,
4. raises or cancels escalations,
5. asks for or withdraws the rating request,
6. asks the application to wake at the next check.

Rows other saves also want are taken in `LOCK_ORDER`: ticket, clock, turn,
escalation, rating. `tests/test_lock_order_pg.py` classifies every SQL
statement of five real saves and compares the first touch with that order.

## Hard and soft parts

Rules and clocks are hard: a fault fails the whole save and is never hidden.
Escalations and the rating request are soft: each runs in its own savepoint; if
it fails the ticket change is kept and a `Fault` (ids and codes, never text) is
recorded in the same transaction through the application's `FaultPort`, to be
retried visibly.

## Choices are data

`FlowConfig` holds every name and rule a deployment chooses: subject type,
clock policy, triggers, the words that turn a priority into an escalation
severity, the retry delay and the attempt limit, the rating cycle prefix, the
place levels the rules may be told, and when an existing ticket's change reruns
the assignment rules (`rerun_mode`: any staff update, or only a changed fact).
A word the table lacks is refused, not guessed.

## What the rules may be told

`rule_facts` is the one function that says it. Every fact is plain text or a
list of plain text. A place comes as `PlaceCode(code, level)`, nearest first;
only the codes at a kept level are sent (by default country, state and local
government area), so nothing finer is stored in a decision. Plain text and an
unknown level are refused.

Limits of that: the module trusts the level word it is given. The application
must check each place code against its own list of places before it passes it,
because the module cannot tell a real code from an invented one. Other extra
facts are passed as they are; they are not cut to a level or a length.

## A person's choice is kept

The ticket keeps who chose the assignee, the team and each role. The flow tells
the rules what a person chose, and the rules fill only what is empty. If the
module still refuses a rule's change because a person chose it, or the person a
rule names cannot be assigned, the staff member's save goes through: the team
and the other roles are applied and that person is skipped. Anything else (a
stale version, another conflict) is a real fault and stops the save.

## Timed work and retries

`run_due(flow, db, scope=..., now=...)` is safe to run at any time and in
bounded steps. Failed soft parts are retried one unit each; a retry first locks
and reads the ticket and does nothing if the ticket has moved on (finished,
reopened, a later round). A part that keeps failing is given up after
`max_fault_attempts` and reported once. What a clock tells is written down in
the same save that marks the clock told, so a stop between tickets loses no
alert. `rerun_rules_each` is the bulk "auto assign": one save per ticket.

A ticket another save holds is never waited for: a retry leaves the note, moves
its next try on without counting an attempt, and keeps since when it has been
held; `run_due` reports those held longer than `busy_report_after_seconds`
(`busy_long`). A held ticket does not stand in front of the others. A note for a
ticket that no longer exists is dropped; the bulk request lists such ids apart
(`missing`). An alert is sent through the same check as a retry, so a ticket
finished meanwhile gets none, and a late alert of an old round is never raised
on a new one. A failed "created" alert is retried while the ticket is
unfinished. Before a new rating request is asked, older open ones are
withdrawn.

## Scheduling `run_due`

Yes: the application must schedule `run_due`. The package starts no timer of its
own. Call it when the `WakePort` hint says the time has come (the sooner of the
clocks' next check and the earliest failed part waiting for its retry, read with
`FaultPort.earliest_retry`), and also on a fixed short interval as a safety net,
because a wake is only a hint and a lost one is healed only by the next pass.
A pass is bounded by `limit`; if more is waiting than one pass takes, the next
wake is already due and the next call carries on.

## Reports

`reads.py` gives typed row sources: `ticket_clock_rows`, `late_tickets`,
`results_by` and `first_response_by`. Team, category and priority are the
clock's own, kept when it ended, so a past period stays put; clocks from before
they were kept take the ticket's team now and are counted.

## What the application supplies

`AppFactsPort` (the requester and the place), `WakePort`, `ParticipantPort`
and `FaultPort`. Everything else is read from the ticket and its owners.
`round_of` is the one place that says a round is the ticket's own close count.
