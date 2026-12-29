# Declare a list

Describe the data once; Starter draws the list with search, filters, a person's
own columns, tabs with counts and export. An app writes no list page, reader or
column catalogue.

The example is limited: not everybody sees every record.

```python
ACCOUNT_DATA = query_dataset(
    code="crm.accounts", label="Accounts", model=Account, key="id",
    organisation=Account.tenant_id, permission="crm:read",
    export_permission="crm:export",
    sees_all="crm:all", own=lambda viewer: Account.owner_id == viewer.person_id,
    order=(asc("name"),),
    fields=(
        field("id", Account.id),
        field("name", Account.name, "Name", label_id="crm.accounts.name"),
        field("status", Account.status, "Status", ColumnType.CHOICE,
              choices=STATUSES, label_id="crm.accounts.status"),
        field("phone", Account.phone, "Phone", label_id="crm.accounts.phone",
              private=True, permission="crm:contact"),
    ),
    filters=(search("search", "name", "phone"), equals("status")),
)
ACCOUNTS = list_of(
    ACCOUNT_DATA, title=LocalizedText("crm.accounts", "Accounts"), route="accounts",
    columns=("name", "phone", "status"), link="/crm/accounts/{id}",
    filters=("status",), tabs=("status",), export_permission="crm:export",
    unindexed_rows=10_000,  # or an index on (organisation, column) for each
)
# manifest: datasets=(ACCOUNT_DATA,), column_catalogues=(ACCOUNTS.catalogue,),
#           lists=(ACCOUNTS.spec,); the page is one `list_slot`.
```

## Who sees what

Say one of the two, never neither:

- `sees_all="crm:all"` with `own=`: holders of that right see every record;
  everybody else only the records `own` answers for them.
- `every_reader_sees_all=True`: everybody with `permission` sees every record of
  the organisation. Only where that is true; copied onto limited data it opens
  all of it.

`permission=` on a field is a right of its own: without it the column is left
out, the search leaves the field out without a word (and there is no search box
when none is left), and a filter or sort on it is refused. `private=True` marks a value that is not to be read in passing; a field
whose name looks sensitive must say `private=True` or `private=False`. A private
field may be searched, filtered and sorted only when it has a right of its own,
and then by its holders. It is never a
tab, the data's `order` or the list's first sort. A private field is searched
from 4 characters; with `whole=True` (bank account, NIN, BVN) by its whole value
only, and it is never sorted. Passwords, tokens and keys are refused on every
road.

Every field that is shown needs a `label_id`.

`tests/plans_list_example.py` is a fuller example with relationships and counts.

## More words

| Need | Declaration |
|---|---|
| Filter by a related record, at most two steps | `related("profile", through(Offer.id, Link.offer_id, organisation=Link.tenant_id, permission="catalog:read"), end=Link.profile_id, record="catalog.profiles")` and `FilterSpec("profile", words)` in the list. A step reads: from this column of the record, to that column of the next table, within its organisation column, for holders of the right. The choices come from the `record=` data with the person's own rights; above 500 the filter is also searched by typing. |
| Count related records | `counts=(counted("subscribers", "Subscribers", via=Sub.offer_id, organisation=..., permission=...),)` |
| Open on a tab | `tabs=(TabSpec("active", words, {"status": "active"}, opens=True),)`. "All" is then at `?tab=all`. |
| Say which roads a field is on | `uses=LIST | FILE | SEARCH` on every field, or on none. |
| A table with no organisation column | `organisation=THIS_ORGANISATION`, and `install_this_organisation(id)` once at assembly. |
| Name a record | `title=("code", "name")` |
| Records that may be newly chosen (kept on the data; nothing reads it yet) | `offered=Account.is_active` |

## Summary cards

```python
cards=(
    figure(label=LocalizedText("ap.total", "Total Matches"), total="matches"),
    figure(label=LocalizedText("ap.vendors", "Vendors"), filters={"kind": "vendor"}),
)
```

A card is a `figure`: a count, or with `total=` a sum, over the open tab, the
search and the filters, with the person's rights and records. `total` is a
whole number, a decimal or money; money stands per currency (the data's
`currencies=`), never added together. A person without the field's or the
filter's right gets no card. A card with filters opens those records.

`views=` is reserved: only `("list",)`.

## Kinds of action

An action says its kind (`how=`). `HARD` (preview, confirm and a compulsory
reason) is only for money corrections (voiding, reversing, refunding, crediting,
writing off), ending or suspending an account or service, giving or withdrawing
special access, and removing for good. Everything else that changes a record is
`CHANGE`: editing, assigning, ordinary status moves, deleting to the bin. Whether
a `CHANGE` asks a reason is the setting "Reason for changes", off by default. An
action that already asks its own reason code asks nothing else.

An app that does not run Starter's outbox relay calls
`dotmac_kernel.messaging.relay_process.purge_list_keys(runtime)` once a day from
its own schedule. It needs this before its first page with these actions;
without it the repeat-protection rows only pile up.

## Forms and their commands

`record_kind(data, ..., create=form(right, create_payee), change=form(right,
change_payee), actions=(action("archive", label, right, archive_payee),))`. The
owner writes one command each:

```python
def create_payee(ctx, values):  # returns the new record's id
    return payees.create(ctx.db, ctx.tenant_id, **values).id


def change_payee(ctx, record_id, values):  # returns nothing
    payee = payees.get(ctx.db, ctx.tenant_id, record_id)
    if "name" in values and payees.name_taken(ctx.db, values["name"]):
        raise FieldErrors({"name": NAME_TAKEN})
    payees.apply(payee, values)
```

- Every command but `create` is `(ctx, record_id, values)`; the other actions
  of a kind are the same. `record_id` has the key column's type (a `UUID` for a
  UUID key).
- `values` is one mapping of fields and questions (`ask`), by name. Each is
  typed: `str`, `int`, `Decimal`, `bool`, `date`, the enum of an enum column;
  `None` when empty. Text too: a command never gets `""`.
- Fields: a change carries only those the person changed. One they did not touch
  is not there, is not checked and is not rewritten. A new record carries every
  offered field, except an empty one whose column can't be empty and has a
  default.
- Questions: every one is there, touched or not, and checked; a required one
  left empty is refused. A change form with questions says `now=(ctx,
  record_id)`, which answers each of them (`None` for empty) and no field.
- With nothing changed the change command does not run.
- A column default is applied by SQLAlchemy to an attribute given `None`. A
  command that builds the model this way writes `sqlalchemy.null()` to keep a
  value empty.
- `create` returns the id, of the key's type; every other command returns
  `None`. Anything else is a fault and nothing is saved.
- To refuse, raise `ActionRefused(word)` or `FieldErrors({name: word})` with a
  word listed in `refusals=`. Any other word is not shown: the person gets the
  general failure and its reference.
- A command never commits or rolls back: the runner saves once per click.

A field marked `FORM` takes its type, heading, message id and an enum's choices
from the column when they are not said. After a refusal, an error or a second
send the form is drawn again with what was typed; after a colleague's change
only the boxes the person touched keep their value.

A field with `record="<data code>"`, or a question `ActionField(kind="record",
record="<data code>")`, is picked from that data: the records the person sees
that its `offered=` allows, searched by words past the first 500. The command
gets the key. What a record already holds stays, chosen or not allowed anew. A
person who may not see it is told only that it is set; it is kept. A money field
names its currency column (`currencies=`), and an amount is held to that
currency's decimals.

## Refused

- A private field without its own right as sort, order, filter or search; any
  private field as a tab or fixed order; a private or unmarked field as the
  title.
- A password, token or key as a field.
- A sorted or filtered column with no index, unless `unindexed_rows=N` states up
  to how many records the list is fast.
- A count or relation filter over data limited by person.
- Anyone but staff (`Viewer.audience`).
- Marked data asked on a road no field is marked for. File export and reporting
  do not yet say their road, so they refuse marked data.

## Test it

Every declared list passes `dotmac_kernel.testing.list_conformance.assert_declared_list`
with a few sample rows: organisation, columns, filter equals export, rights, tab
counts and limits.
