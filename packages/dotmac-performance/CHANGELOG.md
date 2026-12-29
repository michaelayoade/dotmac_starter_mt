# Changelog

## A goal's best value reaches its target (unreleased, not tested)

- D-2471: a value past the target no longer ends in an error where the goal's
  "Value beyond which no more counts" is at or short of the target. Such a value
  is refused in words when a goal is saved.

## Record buttons take the id they are handed (unreleased, not tested)

- D-1907: these ended in an error at every press: ask for feedback, the goal buttons, goal from a template, approve a measure. No check, right or amount changes.

## A printed day is the company's (unreleased, not tested)

- D-1880, D-1881: a day printed or taken from a stored moment is the company's
  (was world time). Ahead of world time, from 23:00 to 00:00 world time, it now
  says the next day. Files and records already made stay as they are.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _approve, _complete,
  _result, _send_review, _send_self, _tell, day_for. In a company ahead of
  world time, between midnight and one o'clock: a date of today is taken where
  it was refused as later than today (wider), and what ended yesterday counts
  as ended (narrower). Stored moments and days already stored stay as they
  are.

## Staff are asked of people (unreleased, not tested)

- Same rows as before; the staff table is no longer read here.

## Who a leader's team is comes from people (unreleased, not tested)

- D-1612: a suspended leader, or one past their last day, has no team.
- D-1611: no leader of the person who appealed handles the appeal, also the
  one above where they hold the post above their own, and every one of two.
- D-1599: the reviewer and the leader of a plan are the person's "Reports to".
- D-1672: for somebody who has left, the leaders of the last working day are
  still kept out of the appeal.

## 0.1.0a1

- An improvement plan takes files while it is open (not tested).
- A plan's files, and their names, ask the right to its health cause as well
  (`file_rights`). Not tested.

- Result areas, goal templates and appraisal templates whose weights make 100.
- Goals with measured values that are only ever added.
- Appraisal rounds, appraisals, feedback by others.
- Improvement plans, scorecards, weekly meeting reports.
- Ready reports and lists on the employee's page.
- A goal may follow a measure of another module.
