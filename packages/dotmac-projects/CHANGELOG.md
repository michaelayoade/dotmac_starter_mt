# Changelog — dotmac-projects

## 0.1.0a2 — UNRELEASED

Allocated development version; not published. 0.1.0a1 is published and tagged and
its `pj_0001` bytes are unchanged.

- Adds `project_comments` through the additive `pj_0002_project_comments`
  migration: comments on a project or on one of its tasks. `project_id` is always
  set, so the composite key makes a task of another project impossible. Proposed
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
