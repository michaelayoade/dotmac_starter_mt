# Changelog - dotmac-portal

## Calls the type check could not follow, and presses (unreleased, not tested)

- A kind or line whose data can't say who may read it is not shown, and one whose reader totals nothing has no totals (both ended in an error). No kind of today is one.
- A mark on a route function is written into its `__dict__`; read as before. No change.

## Record pages with lists under them open (unreleased, not tested)

- D-1847: the list under a record is asked with `DatasetQuery.under`, not as a filter by a field the person isn't given.

## "My records" switched off leaves the menu (unreleased, not tested)

## Staff's own records have a switch (unreleased, not tested)

- "Staff see their own records" on the portal's settings page, on by default, under the new
  right `portal.manage`. Off: those pages answer 404.

## The way to reply is a point (unreleased, not tested)

- `portal.reply`: a module contributes its `Reply` with the kind it answers; `install_reply` is gone.
  `Reply`, `Theirs` and `REPLY_POINT` are at the front door.

## One module, and a link for each outside portal (unreleased, not tested)

- `dotmac_portal.module` replaces `portal_module(facets)`. The customers', resellers' and
  contractors' pages come where the application lists that sign-in; staff's "My records"
  comes with the module. Route names of the outside pages carry the link's code. Each outside portal's page titles are words of its own (`portal_<audience>.page.*`).

## A questionnaire already answered, or closed (unreleased, not tested)

D-1791: on a person's own record page "This has been answered already." and
"No answers are needed any more." stand where the answer was refused (before:
"There is no such page" for a second answer), and a repeated press goes back to
the record. Nothing in this module changed: the kernel says both.

## Jobs of the other application (unreleased, not tested)

- A box whose search words may not stand in an address is searched by POST (D-1361).

## Waiting with a last day (unreleased, not tested)

The day a definition names is said with what waits.

## Unreleased

- A module can give a portal a page of one's own that is no record
  (`portal.own_page`: lines to read, or choices to tick); the portal draws it
  and puts it in its menu (not tested).

- A hidden value on a person's own record is drawn only where offered, with
  what is held, a tick and a second box where asked (J26; not tested).
- Addresses open in the phone's own map; a person may show their own file to
  the audiences the company allows; a kind may draw detail beside an
  outsider's record (not tested).
- A record page lists the files marked for the audience and downloads them.

## 0.1.0a1 (unreleased, not tested)

- Hidden values on a person's own record: Set or Not set and a new value (not tested).
- `portal_module({audience: facet})`: start page with counts, menu, own records
  and details, changing opened fields, actions, CSV file; renameable words.
