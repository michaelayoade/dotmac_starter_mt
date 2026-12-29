# Changelog — dotmac-forms

## A public name for another module's step (unreleased, not tested)

- `QUESTIONNAIRES_V1` is on the front.

## Actions that always ended in an error (unreleased, not tested)

- D-1822: a public form asking a yes per channel names the channel.

## Questionnaires and public hand-in are at the front door (unreleased, not tested)

- Sections, questions, publishing a questionnaire, the public hand-in shapes and `templates_dir` are given by `dotmac_forms` itself.

## A yes per channel on a public form (unreleased, not tested)

- Where the application sets connections up, a public form whose target keeps a
  yes per channel shows one unticked box per connected channel that may carry
  offers; otherwise one tick, as before.
- Step `fm_0004_agreed_channels`: what was agreed is kept beside the hand-in;
  who handed it in stays "public". Nothing is filled back.

## The questionnaires there are (unreleased, not tested)

The road lists the declared questionnaires a page can draw, for fields that
name one.

## Answers about a record are the owner's to take (unreleased, not tested)

D-1791: the staff page asks the record's owner before it draws and again when it
saves, as the portal does; the subject is the one the owner names, never the one
the browser sends. Narrowing: Q1 Forms' right alone no longer answers about a
record the person can't change; Q2 none about a finished or cancelled visit, or
about a kind that asks nothing; Q3 no second answer about the same record.

## A refusal is said, not "something failed" (unreleased, not tested)

D-1356: sentences for a person are a `Refused...`, a kernel refusal too; the
module's other bare errors are faults and start "fault: ".

## Closing a public form names its step (unreleased, not tested)

The status is written inside `acting` with the step `close`.

## Closing a public form names its step (unreleased, not tested)

The status is written inside `acting` with the step `close`.

## Questionnaires and public hand-in are at the front door (unreleased, not tested)

- Sections, questions, publishing a questionnaire, the public hand-in shapes and `templates_dir` are given by `dotmac_forms` itself.


## 0.2.0a1 — unreleased

- A form is made, renamed, given its questions, published and taken offline on
  its own record (D-1687; not tested). Publishing does not open anything: "New
  public form" still does, and an open form keeps its version. "Asks" is what is
  published; a waiting change is shown beside it. "Read as" fits the kind of
  question, and a question's words never give it a name the page sends itself.

- A setting shuts every public form at once (`public_allowed`, on by default).
- `publish_questionnaire` publishes any questionnaire, declared or not.

- The questions of a questionnaire are one shared template.

- Batch structural answer validation in a private native extension, preserving error ordering, Unicode and public Python contracts.
- Include pinned standalone native build inputs in the source archive.


## 0.1.0a1 — 2026-08-22

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `8f52abc4` by release run `32570338444`.
The composition check registered this manifest alongside none — first of the set
against published kernel `0.1.0a88` before the tag was written. Publication
composes nothing into an assembly and adopts nothing.

- Port ERP's seven-table definition/version/submission behavior into the
  tenant-only `fm` lineage.
- Freeze published versions with deterministic content digests and validate
  typed, idempotent submissions while preserving answer snapshots.
