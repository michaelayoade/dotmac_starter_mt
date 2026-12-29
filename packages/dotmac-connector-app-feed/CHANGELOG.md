# Changelog

## A restored publisher (unreleased, not tested)

- D-2508: another restore mark pauses the list as `source_restored`, no longer as
  `answer_unusable`. Needs the integration module that has `SOURCE_RESTORED`.

## 0.1.0a2 (unreleased)

- Also answers `app.feed.file.v1`: one file of a record, at most 20 MB, with
  the publisher's checksum; "gone" and "too large" are final (not tested).

## Jobs of the other application (unreleased, not tested)

- Second connector `other_app_search` with a key of its own (D-1361).


## 0.1.0a1 (unreleased)

- The summary passes on the ids the publisher no longer sends (`left_out`).
- Also answers `app.feed.keys.v1`: every id and version of one list, at most
  50 pages or 120 seconds, saying when that was not the whole list (not tested).
- The fields the publisher offers are part of the event id, so "Read again" after one more field takes the records in instead of failing (D-1213, not tested).
- Each record carries the publisher's restore mark (not tested).
- A 409 answer is tried again, not passed to a person (not tested).
- Each record carries the publisher's restore mark (not tested).
- The summary passes on the ids the publisher no longer sends (`left_out`).
- Read another application's change list, one page per poll, deletions included.
