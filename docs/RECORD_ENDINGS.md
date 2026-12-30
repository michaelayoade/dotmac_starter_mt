# How a record says how it ends

Three words, all declarations. Nothing refuses by them yet; the table in
`RELATIONSHIPS.md` shows what is still not said.

| Word | Where | Says |
|---|---|---|
| `ends=` | `kind(...)` | `BIN` (made by mistake, nothing points to it), the yes/no or date field that ends it, or `kept("why")`: never removed; or `removed_only("when")`: removed for good under that condition only |
| `fixed="why"` | `kind(...)` | never changed, and so never removed |
| `undone_by=` | `action(...)` | the action that undoes it, or `"can't be undone, because ..."` |

Choose by what the business needs, not by what the code does today:

1. Money, evidence, contracts, and anything another record points to, is never
   destroyed. It is closed or ended: a field, or `kept`.
2. A plain list ends by "no longer in use": name its `active` field.
3. `BIN` is only for what was made by mistake.
4. Name an undoing action only when it exists. Where one is really needed and
   missing, list it for the owner; don't write "can't be undone" to hide it.
5. If you can't tell, leave it out. "Not said" is an honest answer.

## Examples

A plain list:

    existing(ItemCategory, kind("item_category", ..., ends="active"), ...)

A money record:

    kind("usage_credit", ..., ends=kept("Money given back, with who agreed."))

A contract or agreed terms:

    kind("payment_arrangement", ..., ends=kept("Agreed terms of payment."))

A relationship (a link between two records, ended with its date; the history
stays):

    kind("reseller_customer", ..., ends="ended_at")

An action and its undoing:

    action("qualify", ..., undone_by="reject")
    action("reward", ...,
           undone_by="can't be undone, because a reward once given stays recorded")

A new record, link or action must answer all of it: run
`python scripts/module_catalog.py --completeness-check <base commit>`, which
`compose.sh` does against the shared line.

## What the framework does with these answers

- A kind whose `ends=` is a field is not offered for a new choice once ended (the
  yes-or-no is no, or the day or moment is set and not later than the company's
  today, or than now). What points at it stays.
- Before a record goes to the recycle bin the framework names who still points at
  it (foreign keys and `of=` references) and refuses. `bin_lets_go=True` on the
  kind lets it go. Parts that go with it are not counted.
- A numbered line added to or removed from a record past its first status, or a
  form field of one changed, is listed (`write_rules.listed()`), unless the
  lifecycle keeps `lines:<kind>` open or the record's own command or action
  writes. It is refused only once a full run lists nothing; the general form
  refuses already.
