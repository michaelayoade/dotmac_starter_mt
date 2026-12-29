# Changelog — dotmac-party

## The step waits for its last need alone (unreleased, not run)

- D-2607: pt_0002 named needs that another of its needs already implies, and an
  upgrade could break off on it. It still asks the database for all of them, and
  the same steps come before it. Corrected in place: never released.

## A sign-in question that no longer holds says why (unreleased, not tested)

- D-2446: "yes" after the address was removed, used by another sign-in, or the
  sign-in was changed gave an error page. The page now says which it was.

## Unreleased (28 December 2026)

- Removed: the membership and relationship records, their four rights and their
  calls are gone (left over). Changing the kind and merging still refuse where
  membership rows exist. The table, its rows and its upgrade steps stay.

## Merged into is answered for who sees only their own (unreleased, not tested)

- D-1868: the filter and the list's own condition each walk the merges; under one name the statement could not be composed.

## The open days are the company's (unreleased, not tested)

- D-1874: a record with first and last days (a supplier's running contract) is
  running by the company's day, in lists and in every check of a change.
  `AddressScope.within` takes the session first. From 00:00 to 01:00 company
  time (ahead of world time): what ended yesterday gives no sight and no change
  (narrower), what begins today does (wider).

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _checked,
  ask_identity_check, change_contact_value, identity_captures.py,
  make_main_value, record_own_confirmation, set_birth_date. In a company ahead
  of world time, between midnight and one o'clock: a date of today is taken
  where it was refused as later than today (wider), and what ended yesterday
  counts as ended (narrower). Stored moments and days already stored stay as
  they are.

## The merge preview and the ways of a person can be read (unreleased, not tested)

- D-1894: both called `ctx.say`, which a list context hasn't, and ended in an
  error. They say the declared words themselves, as the kernel's lists do. No
  right or rule changes.

## A number given up keeps nothing (unreleased, not tested)

- D-1753: **narrows**. An address its holder gave up is unconfirmed, and a
  phone number keeps no yes on SMS or WhatsApp.

## A contracted supplier's phone follows the contract's right (unreleased, not tested)

D-1750 (N1): `Named.read_right` replaces `colleague`. Through a company contact,
the phone of somebody under a running contract is for who reads that contract.

## A name can be offered by dates, and without withholding (unreleased, not tested)

D-1750: `Named` gains `first_day_column`, `last_day_column` and `colleague`.

## Only the holder's confirmation opens another channel (unreleased, not tested)

- D-1748: a colleague's or the employer's confirmation of a phone number leaves
  a yes on another channel uncounted. One rule forgets a yes, everywhere.

## Whose a blocked address is (unreleased, not tested)

- Gives `template_studio.blocked_scope`; `Opener.customer` says which openers
  are customers and their contacts (D-1796).

## A vendor's question at the front door (unreleased, not tested)

- `ask_sign_in_address`, `take_back_sign_in_question` and `VENDOR_SIGN_IN` are
  exported by `dotmac_party`. No behaviour change.

## An old yes to offers does not start to count (unreleased, not tested)

- One rule on every road where a way comes back into use, is confirmed or gets
  another value: a yes that did not count, or that was said for another value,
  becomes "unknown". A "no" stays. A yes the holder gives or repeats counts.
- D-1747: an address its holder says is no longer theirs keeps no yes.

## An ended phone or e-mail can be added again (unreleased, not tested)

- D-1709: it comes back into use unconfirmed; a yes to offers becomes
  "unknown", a "no" stays.

## A merge opens no offer on a claimed way (unreleased, not tested)

- D-1708: where the way that comes into use was only claimed, a yes to offers
  on it becomes "unknown"; a "no" stays.

## `PartyContactPoint` leaves the front door (unreleased, not tested)

- A table is no other module's to read; ask by the queries at the front door.

## `company_people` at the front door (unreleased, not tested)

- A company's active contacts, as named columns.

## A merge keeps the number in use (unreleased, not tested)

- D-1695: in use only on the record merged away, a number comes into use on the
  one that stays, not confirmed; a "no" to offers stays.

## "Possible doubles" forgets what was merged away (unreleased, not tested)

- D-1598: the other record must be active and not merged away, so the one that
  stays is no longer listed for ever.

## Contact ways are asked, and a merged record has none (unreleased, not tested)

- `ways_seen`: other modules ask it instead of reading the contact table.
- D-1598: a record merged into another counts for nobody in `ways_seen` and
  `address_holders`; what both records had is the kept one's alone.

## A shut portal mails no link on a confirmed address change (unreleased, not tested)

## `merged_from` at the front door (unreleased, not tested)

## The employer's addresses, asked (unreleased, not tested)

- `addresses_by_employer`: the work e-mails an employer recorded.

## Front door names (unreleased, not tested)

- What other modules used from `directory`, `contracts`, `openers`, `service` and
  `identity` is exported by `dotmac_party`. No behaviour change.

## A yes that is only claimed counts for nobody (unreleased, not tested)

- D-1621: a yes counts only from a record an offer may go to; a "no" counts from
  every record, as before.

## A second yes at a number had before (unreleased, not tested)

- D-1609: `say_yes` brings an ended row back as a new claim instead of stopping
  the save; it is at the front door and named as a maker of a contact way.

## A yes is words beside the number (unreleased, not tested)

- "Phones and e-mails" no longer lists a row that stands only for a yes; the
  phone row says "Agreed to offers by ...".

## Who an offer leaves out (unreleased, not tested)

- `left_out_of_offers` counts, without a name, who answered about offers and gets
  none on a channel: no address, stopped, or no yes for it.

## A yes belongs to a number and a channel (unreleased, not tested)

- `say_yes` records a yes for one channel; it opens offers and nothing else.
- A "no" on a phone number counts for every channel that writes to that number.
- A changed or ended address or number keeps no yes; a "no" stays (D-1589).
- `contact_addresses` leaves out rows open for offers only where the caller says
  `offers=False`; every caller says which (D-1604, D-1605 repaired: a yes no
  longer opens a number somebody only claimed).
## A contact ends with the last row (unreleased, not tested)

D-1590: who gave something through a company contact is told only when the person's last active contact at that
company ends; a portal role at a customer stays while either kind of contact stands.

## A question for a vendor's person (unreleased, not tested)

The supplier portal's sign-in can be asked from a vendor's person (`sign_in_address.VENDOR`).

## Inviting a new customer (unreleased, not tested)

`ways_held`: a person's e-mails and phones with when and by whom (not tested).

## Unreleased

- An address staff type when they make a person or add one keeps who typed it.

## Who may merge (unreleased, not tested)

- D-1528: a merge and its preview also ask the right of records a module speaks
  for only in a merge; without a right the preview names no sort and no count.

## Names at the front door (unreleased, not tested)

- `dotmac_party` gives `opening_rights`, `make_company`, `NewCompany`, `Reach` and
  `PossibleDouble`; the modules that use them no longer reach past it.

## Rights a page looks up (unreleased, not tested)

- D-1453: a page looks up the rights its own code and its boxes ask (the start check's findings).
- D-1453: `openers.asks_of_can` says what a handed-on `can` may be asked.
- D-1448: Phones and e-mails, Possible doubles, Identity details and the new-contact form look up the rights their rules ask (not tested).

## A company contact's phone and e-mail (unreleased, not tested)

- D-1433: staff read and change them through the company contact, where no record of the person is hidden from them; never for somebody who signs in. Likely doubles look among these people too. Never a colleague (C1).

## A new supplier and contact on their own page (unreleased, not tested)

- D-1398: the company contact form takes a person already known or a new one with a phone or e-mail, says the likely doubles, and saves both in one; a contact's name is read by whoever sees the company (not tested).

## Unreleased

- D-1397: company contacts and identity rows are read by who sees the company or person through a running record, no longer by whoever holds the read right (narrowing; not tested).
- D-1396: a new point `party.names` (`openers.Named`): a module names records whose person staff may choose by name. It opens nothing: no change, no identity, no merge, no phone (not tested).

- Sending an identity paper in moves by its declared step (not tested).
- A visit's identity paper: the date of birth and how the customer agreed are not written into the history. (not tested)
- A technician can send an identity paper, and after the visit a sent one is
  filed by its own step and closed to them (D-1062; not tested).
- The refusal to merge one's own record also names a Super administrator (D-1181, words only).
- Putting two persons together: a "no" to offers on one record ends the other's "yes"; nobody merges their own record while somebody else can; the earlier record's page shows the ids changed to who may merge. (not tested)
- A closed record still opens a person's identity details for reading; a Super administrator always reads them; the consent words are read under the same rights and no longer stand in the history. (not tested)
- Date of birth, gender and tax number on the identity list and page also ask the
  identity right of the records that open the person (not tested).

## 0.1.0a1 — 2026-08-21

- A merge gives nobody access: refused while the one merged away has a portal sign-in or right the other lacks. It keeps the ids of what it changed (`pt_0005_merge_moved_rows`), and whoever sees the one kept sees the earlier record (not tested).
- Changing a person into a company, or back, records the old names in the audit (not tested).

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `20d24703` by release run
`32479186614`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

Initial audit-complete tenant Party-context candidate, sourced product-first
from Sub:

- concurrent temporal business roles from an open declaration registry;
- directional role-to-role relationships that never grant access;
- Person-to-Organization memberships with bounded scope as an authorization
  input, never an authorization decision;
- contact-point normalization with provider-scoped social identity and separate
  verification/consent evidence;
- tenant-scoped external-reference provenance;
- five-table `mod_party` lineage with composite tenancy and forced RLS.

No release, product composition, data migration, or writer cutover is implied.

## 0.1.0a2 (unreleased, not tested)

- One road to a person or company, with doubles shown first, and one recorded merge.
- Openers: a change asks the right of every running record that points to the party.
- Identity details under their own rights; sealed number, consent, check, "shown" recorded.
- Company contacts. Lineage step `pt_0002`.
