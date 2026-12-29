# Saying what is open in the register (stage 12.6)

One rule: say what the code does, having read it. Open is better than guessed.
The register and the figure are in `docs/RELATIONSHIPS.md`.

| What is open | Where it is said |
|---|---|
| A link from a record | the record's definition (`dotmac_kernel.doctype`) |
| A link from a table that is no record | `table_words.say`, next to the model (below) |
| An entry at an extension point | the point's owner, `docs/POINT_WORDS.md` |

## A table that is no record

For each table, answer four questions from the code:

1. **Read:** which right do the pages and downloads that show it really ask?
2. **Write:** which commands, declared actions, jobs and event handlers write
   it? All of them.
   Where no command names a write, name the function:
   `"dotmac_documents.service:add_version"` (only that it exists is checked).
   A page's own route or a service called straight is named so too; never
   name the nearest command instead. If you can't tell every writer, leave
   the table open and report it. A record's action is
   `"<module>.<record>.<action>"`; a job or task `"<module>.<code>"`.
3. **Sees:** whom does the code narrow it to (own data, private work), or
   nobody outside staff?
4. **Or shown nowhere:** only the module's own code reads it.

```python
from dotmac_kernel import table_words

table_words.say(Model, read=(...), written_by=(...), sees=table_words.STAFF)
table_words.say(Model, written_by=(...), shown=False)
```

`sees` has no default where the table is shown: look, then say it.

Where the right differs by row: `table_words.entry_right("<point>")` (the
right each entry names) or `table_words.OF_THE_RECORD`.

A writer named only as a function is counted apart ("said, not enforced").
Actions are `"<module>.<record>.<action>"` or `"<list>.<action>"`.

A page an outsider opens by a link: keep the staff's right in `read=` (leave
`read=` out where no staff page shows the table) and say
`sees=table_words.by_link("what the link opens", ends="when it ends")`. Never
for a table whose rows also hold other people's data.

Never take an answer from the record above: a line is often written by another
command under another right, and read under its own.

**Done well** (`expenses.claim_liabilities`; its owner still checks it):

```python
table_words.say(
    ClaimLiability,
    read=("expenses.claims.read",),
    written_by=(
        # accepted: booked by hand, or when approval completes
        "expenses.expense_claim.book",
        "dotmac_expenses.approval:submit_claim_for_approval",
        "dotmac_expenses.approval:vote_on_claim",
        "dotmac_expenses.approval:complete_claim_task",
        "dotmac_expenses.approval:reconcile_claim",
        # settled: from an advance, by hand, by the bank file
        "expenses.expense_claim.use_advance",
        "expenses.expense_claim.pay",
        "dotmac_expenses.bank_pay:_claim_paid",
        # settlement taken back, on the claim and on the advance
        "expenses.expense_claim.take_back_payment",
        "expenses.cash_advance.take_back_use",
        # written down and reversed
        "expenses.expense_claim.withdraw_approval",
        # imported history
        "dotmac_expenses.liability:admit_historical_claim_liability",
    ),
    sees="a person the liability of their own claim",
)
```

Done well means: every writer found by searching for the model and following
each save back to its command (approval, the bank file, a correction and an
import are easy to miss); the right taken from the page's declaration; `sees`
true of every page and download.

**Done badly:**

```python
table_words.say(
    ClaimLiability,
    read=("expenses.claims.read",),     # copied from the claim
    written_by=("expenses.expense_claim.submit",),  # the claim's first command
)
# and sees=table_words.STAFF, chosen without looking
```

It passes the checks and is false. The register checks only that the right and
the names exist and that a command held as a constant writes the table. It does
not check that the list is complete, that the right is the page's, or who sees.
Each such answer reads "by hand:" and is counted on its own line.

A table that a money check or control total names in its SQL is shown to whoever
solves the exception: `read` names `accounting.exception.read`, and `shown=False` is
refused. A check that is a function isn't read, so follow it yourself.

## Counting

`make relationships` (commit nothing it writes; the keeper does) and read
"Stage 12.6: what is left to say". "Tables to define" is the tables still to be
said; one `say` closes every link of its table. "Said by the owner by hand" is
what rests on your word. Report both, with what you left open and why.
