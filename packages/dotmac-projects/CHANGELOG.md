# Changelog — dotmac-projects

## The step waits for the persons it points at (unreleased, not run)

- D-2591: pj_0003 asked the database for `party_person_catalog.v1` and did not wait
  for the step that makes it.

## The list opens once a record exists (unreleased, not tested)

- D-1954: the list, page and buttons of projects failed as soon as one record
  was there: a button's opening left questions out. No check, right or amount
  changes.

## Whose job it is, for a request to a store (unreleased, not tested)

Says which tasks are given to a person, so that they may ask another
application's store for them and see the requests of one's own tasks. New link: inventory (optional).

## A printed day is the company's (unreleased, not tested)

- D-1880, D-1881: a day printed or taken from a stored moment is the company's
  (was world time). Ahead of world time, from 23:00 to 00:00 world time, it now
  says the next day. Files and records already made stay as they are.

## The open days are the company's (unreleased, not tested)

- D-1874: who left a project is judged by the company's day (lists, a task's own
  page, the joining and leaving lists). From 00:00 to 01:00 company time (ahead
  of world time) a person who left today sees nothing already (narrower).
- A joining or leaving list starts at the company's midnight of its first day
  (was world midnight). New lists only.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _reached, _rows,
  _set_rate, make_time_entry, remind_overdue. In a company ahead of world
  time, between midnight and one o'clock: a date of today is taken where it
  was refused as later than today (wider), and what ended yesterday counts as
  ended (narrower). Stored moments and days already stored stay as they are.

## A leader's team time opens (unreleased, not tested)

- D-1802: the list ended in an error for anybody who leads someone.

## What the billing forms show reads the project by its id (unreleased, not tested)

- The agreed-rate and billing forms give the project's id as text to their
  own readers; they now take it as an id, as the other forms do.

## Names asked at the front door (unreleased, not tested)

- Files, imports, forms and document-rendering names come from the owner's
  front door. No behaviour change.

## Staff are asked of people (unreleased, not tested)

- Same rows as before; the staff table is no longer read here.

## Customer accounts are asked of customers (unreleased, not tested)

- Same rows as before; no table of customers is read here any more.

## An offered project moves by declared moves (unreleased, not tested)

Waiting, taken and changed are declared moves with the functions that write them;
any other change of an offer's standing is refused.

## A private list is not named on other records (unreleased, not tested)

- D-1771: somebody's leaving list is offered in no box of another module's record, and is not taken there by number, file or API. Its own tasks, steps and boxes are as before.

## A leaving list is not for everybody who reads projects (unreleased, not tested)

- D-1694: a project `leaving-*` that is about a person, with its tasks, steps,
  milestones, members, hours and waiting, is seen by its lead, its members, who
  holds a task in it, and who holds `people.employee.end`; one's own hours stay
  in sight. A box elsewhere that offers projects may leave such a list out also
  for who holds that right. Joining lists are as before.
- Who is still a member is asked with today's date as a value. With the
  database's `current_date` in it, a list refused the condition, so the tasks of
  who may not read every project could not be listed.
- A leaving list and its tasks say "Last working day", asked of People at that
  moment, to its lead, its members, who holds an open task in it, and who has
  `people.last_day.read`.
- D-1698: a leaving list and its tasks are never told to another application.
  One told before is told as gone, as a removed project is.

## A barred supplier is no new contractor (unreleased, not tested)

New point `projects.contractor_bar`, asked when a contractor is newly chosen.

## A project's budget asks a right (unreleased, not tested)

D-1656: the budget, its currency and the lines "Budget" and "Left" under "Budget and
cost" ask `projects.budget.read`, which "Make and change projects" opens. It opens no
project.

## One's own task of no project (unreleased, not tested)

D-1769, widening: who holds a task that belongs to no project marks it done. `TaskCreate` takes `assignee_id`.

## The sale link moved to sales (unreleased, not tested)

- `projects_sale_customer` is in dotmac-sales now; this module no longer needs dotmac-sales.

## Joining and leaving lists beside the staff records (unreleased, not tested)

- `checklists` (module `people_lists`) and the `staff_steps` link come from
  dotmac-people, unchanged: same codes, settings, pages and rights. They load
  only with People (extra `lists`).

## A task's files are added by who reads them (unreleased, not tested)

- D-1489: where a module keeps the files of a task from some people, they can no longer add one or take one off. A done task keeps its papers.

## Files on a task's page (unreleased, not tested)

J45: who may change a task adds a file on the task's own page, and takes off what
staff added, in every status but cancelled. Who reads them is unchanged.

## The owner of a record ties it (unreleased, not tested)

- D-1402: whoever says what a project offer is may undo the match (not tested).

## Completeness answers (unreleased, not tested)

Says that sending a contractor's paper back is not undone: a corrected one is handed in (not tested).

## Status writes by declared steps (unreleased, not tested)

A step of a staff work list is a declared step the source says (not tested).

## Billing the time goes by the right to change projects (unreleased, not tested)

D-1347: `billing.invoice.draft` is no longer asked. The application contributes `projects.time` and passes it.

## Unreleased (not tested)

- A project type can name the working days a project of it is given; a new one
  without a due day gets it, unless that day is already past (J45; step pj_0014).

## 'Left' of a budget says what it does not count (unreleased, not tested)

- A cost the reader may not see gives no figure; money spent in another currency
  is named beside it; hours with no rates connected are said to be unpriced.

## Jobs of the other application (unreleased, not tested)

- Another application may find a task by title (`projects.task.find_share`, off; D-1361).

## A refusal is said (unreleased, not tested)

- A project, task, dependency, time entry, comment or helper that is refused
  says why instead of "Internal error".

## Sent back visits (unreleased, not tested)

- `cancel_unfinished` is gone: a list taken back is cancelled by `cancel_rest`, which names its cause (D-1323; not tested).
- A step follows what its visit is now: a retried, older event does not open a step done again nor finish refused work (D-927, not tested).
- A step a visit finished is dated when the visit was done, not when that was
  heard, so a send-back still opens it when both come late (D-900, not tested).
- A late "visit sent back" leaves a step that was finished again after the
  send-back as it is (D-855, not tested).

- A step whose visit is sent back as not good is open again, unless work has
  gone on since.

## 0.1.0a3

- Accepting a paper says a sentence first, and the history says when it was
  accepted by the one who handed it in (D-1211, not tested).
- A template step can be marked "finishing this starts the service"; a done
  visit finishes its step (setting); approved hours are priced at the day's rate
  where one is set, under a right of its own; a cancelled line lets an untouched
  project go (not tested).
- Projects, members, templates, template steps and tasks are defined records
  (pages, lists, API and actions come from the definitions).
- `pj_0003`: a task may have no project; a task has one main person; a project
  has a lead and remembers its template; a template step has days and a person.
- Who lacks `projects.project.read` sees only the tasks given to them and those of
  projects they lead or are a member of.
- "Make a task" for automation rules.
- Project types; a project's customer, ticket, order, quote and budget;
  milestones; hours written by who did them and approved by right; "Budget and
  cost" read from whoever spends on a project (`projects.costs`).
- A cancelled sales order marks what it started; nothing is cancelled by itself.
- A template made for a sold item starts its project when an order line is sold,
  once per line, and tells the order how far it is.
- A template step may ask for a visit; its days are the company calendar's
  working days (`pj_0004`, not tested).
- Dates are changed on the record. Comments, helpers and what a task waits for
  are on its page, also for a task without a project.

## 0.1.0a2

0.1.0a1's `pj_0001` bytes are unchanged.

- Adds `project_comments` through the additive `pj_0002_project_comments`
  migration: comments on a project or on one of its tasks. `project_id` is always
  set, so the composite key makes a task of another project impossible. Accepted
  ownership change (ADR-0051 amendment); see the README.
- Text is never edited. A trigger allows one withdrawal (the line stays, the text is
  hidden) and the erasure of a withdrawn comment's text; the author, date, subject
  and internal flag are frozen. Removing a project or task still removes its
  comments.
- `app_user` receives SELECT, INSERT and UPDATE on four columns only
  (`body`, `withdrawn_at`, `withdrawn_by_id`, `updated_at`); no removal right, and
  nothing for `platform_api`. Row-level security is forced.
- Adds `add_comment`, `withdraw_comment` and `list_comments`, flush-only like the
  rest of the module, with `CommentCreate`, `CommentRecord`, `CommentPage` and
  `CommentPosition`. `is_internal` and `author_id` have no default. Comment text is
  kept out of `repr`, errors and logs.
- Erasing a withdrawn comment's text needs the declared permission
  `projects.comment.erase` (manifest `PermissionSpec`, default role `admin`),
  checked inside `withdraw_comment(erase=True)` through an
  `ActorPermissionReader` before any read or write; with no reader, or when the
  actor lacks it, the command refuses (`CommentPermissionDenied`) and nothing
  changes. A plain withdrawal needs no permission here; who may withdraw is the
  product's decision.
- Downgrade refuses while any comment exists and fails closed for a role that cannot
  bypass row-level security.
- The kernel floor is unchanged (`>=0.1.0a85`); the permission types the module now
  imports exist since a85.

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `20d24703` by release run
`32480272392`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

- Adds the tenant-only `mod_projects` lineage for projects, tasks, templates,
  dependency graphs, and task assignees.
- Ports Sub's stale transition, terminal-state, same-project, acyclic graph,
  and dependency-completion guards into a transport-neutral lifecycle.
- Makes dependency type and lag effective in deterministic template scheduling;
  the sources stored both fields but scheduled every edge as zero-lag
  finish-to-start.
- Keeps product subjects and consequences outside the module boundary.
