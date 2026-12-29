# Changelog — dotmac-records

## The guard of the holds can be made (unreleased, not tested)

- D-2574: re_0009 had one bracket too many, so no database could be made.

## Unreleased (28 December 2026)

- Removed: the custody transfer and preservation check records and calls are gone
  (left over). The table, its rows and its upgrade steps stay.

## What makes these records (unreleased, not tested)

- `pick_list`, `record_comment` and `record_comment_revision` declare `made_by=`.
  Declarations only: no right, road or write changes.

## What waits for me opens again (unreleased, not tested)

- D-1845: the list of mentions takes the fourth argument every work list is called with; with three it ended in an error for every member of staff.

## A printed day is the company's (unreleased, not tested)

- D-1880, D-1881: a day printed or taken from a stored moment is the company's
  (was world time). Ahead of world time, from 23:00 to 00:00 world time, it now
  says the next day. Files and records already made stay as they are.

## The open days are the company's (unreleased, not tested)

- D-1874: a hold's review day begins at the company's midnight. New holds only.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: retire_list. In a
  company ahead of world time, between midnight and one o'clock: a date of
  today is taken where it was refused as later than today (wider), and what
  ended yesterday counts as ended (narrower). Stored moments and days already
  stored stay as they are.

## The bin says what it does with a handler (unreleased, not tested)

- The record type point says each call, and records keeps the words around the
  handler an entry names by path. A fault in a handler is logged with the call.
- D-1895: restoring and removing for good also ask `records.bin.read`; a refused
  press drew the list for somebody who may not see it. Narrowing only.
- The audit number asked of a handler outside PostgreSQL is gone (that road was
  refused before it was reached).

## A withdrawn comment mark is recorded (unreleased, not tested)

`records.comment.mark_withdrawn` was written and not declared, so the writer
refused it and the marks could not be closed.

## Private records on other roads (unreleased, not tested)

A removal held by a hidden record says only to ask a super administrator;
`preview_delete(actor_id=)`.

## Unreleased

- A save of an own field, a list value (rename, move, merge) or the bin's settings from an older page is refused and told (D-873, not tested).
- A company can add needs to a kind of record ("Needed fields", right
  `records.needs.configure`), with a count of the records that would miss one.
  Only additions: a module's need stands locked. Migration
  `re_0007_company_needs`.
- The bin requires `tenant_record_files.v1`, so an application that composes
  records composes files and binds that effect. It no longer reads the files
  schema.
- Declares `python-multipart`, which the removal screens need.
- Removal deletes the record through the kernel; `REFERENCE_POINT` lets a module keep a record it still needs.
- A declared record keeps the file it names (`file_id`) until it reaches a
  final state.
- The shared recycle bin: `records.record_type` extension point, `bin_entries`
  and `bin_type_settings` (`re_0002`), delete, restore, remove now, daily removal
  job (with a limit per run), holds on any part of a record, and the staff
  screen. Needs the next kernel and UI releases.

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `20d24703` by release run
`32480412475`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

- Greenfield-after-inventory managed-record declaration, schedule, legal-hold,
  preservation, custody and disposition authority.
- Independent `re` lineage in `mod_records`, with tenant-composite identity and
  forced RLS on every table.
- Typed opaque seams to source owners, Files, Approvals and Durable Timers; the
  package does not own source-domain meaning, bytes or timer delivery.
