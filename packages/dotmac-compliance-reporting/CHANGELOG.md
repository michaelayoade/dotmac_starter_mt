# Changelog — dotmac-compliance-reporting

## A file added by hand asks the rights of the figures (unreleased, not tested)

- D-1945: a file added to a regulator's sending while it is prepared also makes
  the sending ask the rights of the chosen figures, as the person adding holds
  them. Narrower: it asked nothing for a figure added by hand. The rights are
  asked as the platform has them, not only those the page looked up; a
  sending without written rights starts from all of the module's.

## Holders are told who can open the file (unreleased, not tested)

- D-1930: where the file asks rights of its figures, the notice to look at it
  says "It opens for who may read every figure in it."

## A replacing file keeps the rights (unreleased, not tested)

- D-1928: a new sending added by hand after a sent one asks of whoever opens it
  what that one asked. Narrower: it asked nothing of its data.

## A regulator's file asks the rights of its figures (unreleased, not tested)

- D-1042: the duty's file of the regulator's figures also asks, of whoever
  opens it, the rights of the figures in it: the staff-number and other-figure
  rights, and each measure's own right (and "sees everybody" where its data has
  one). Narrower: whoever lacks one of them no longer opens it. Files already
  made keep the rights they have.

## A printed day is the company's (unreleased, not tested)

- D-1880, D-1881: a day printed or taken from a stored moment is the company's
  (was world time). Ahead of world time, from 23:00 to 00:00 world time, it now
  says the next day. Files and records already made stay as they are.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _make, _set_file,
  _set_term, arrived, calendar_page, job, run_duty_files, run_fill_periods,
  run_send_due, said_it_went, send. In a company ahead of world time, between
  midnight and one o'clock: a date of today is taken where it was refused as
  later than today (wider), and what ended yesterday counts as ended
  (narrower). Stored moments and days already stored stay as they are.

## Who takes over a duty, said here (unreleased, not tested)

- The `people_duties` link is this module's own now: same code and answer.

## Writes by field name name their record (unreleased, not tested)

Loops of `setattr` become the kernel's `write_fields`, which names the record and
never writes its status. Nothing else changes.


## Who takes over a duty, said here (unreleased, not tested)

- The `people_duties` link is this module's own now: same code and answer.

## A file without amounts doesn't wait for the accounting month (unreleased, not tested)

- **Widens** (D-1717): where sending by itself is on, a file that holds no amount goes while the month is open, also for a duty switched on before.

## Unreleased

- Complaint figures of the regulator's file are filed under the regulator's
  categories: a dated list typed on its page; what a filed return used is never
  changed; the rest is "not mapped" with its number (cr_0010, J64; not tested).
- The job that marks another application's figures as last known is the module's own; the app only gives the current connections (not tested).
- Headcount statement: the staff of an ended period, counted once, shown and then
  confirmed by a person; only then in the regulator's file and, with a key of its
  own, read by another application (cr_0009, not tested).
- A shared figure says when it was worked out and until which day the books were
  looked at; received, it is final only after the period and while the sender
  runs. A return whose layout has no Currency column says so (not tested).
- A person with the right may share measured figures of ended periods (totals
  only) with another application through the integrator; received ones can be
  a line of the regulator's file as `application:figure` (cr_0007, not tested).
- A received figure counts only while its connection is on, read within a set
  number of hours and with nothing waiting; else it is "last known" and a hole
  in the file (cr_0008, not tested).
- A figure no line names now is taken back like a switched-off one: no value and
  nothing "said before" (not tested).
- The regulator's file has a currency column, and a figure is "restated" only
  where its value or currency differs from what was last said. An own money
  figure in several currencies is a hole in the file (cr_0008, not tested).

## 0.1.0a1 — 2026-08-22

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `8f52abc4` by release run `32570911954`.
The composition check registered this manifest alongside the five already published
against published kernel `0.1.0a88` before the tag was written. Publication
composes nothing into an assembly and adopts nothing.

- A file whose maker names no right is not made; the duty says why (D-998; not tested).
- "Send by itself" never catches up: only a period ending after the switch went on and the job first ran; never several waiting ones; not with incomplete figures. The duty lists what waits and why (step cr_0008; not tested).
- A duty's file is made (before, none ever was) and "I have looked at it" finds it. A look holds for the files looked at only. Making never sends: a file goes outside by itself only where the duty's "Send by itself" is on, off at the start (step cr_0007; not tested).
- A sent file opens only for who holds the rights of the data it was made from; files from before, only for who reads all of the module (D-949; step cr_0006; not tested).
- Removed the evidence-pack, classification, submission and acknowledgement
  layer (`cr_0005`, refused while any row is kept): nothing reached it.
- Port Sub's anti-fabrication evidence-pack behavior and add immutable
  classification, submission and acknowledgement lifecycle evidence.
