# Words of an extension point

The owner of a point says, once, what it does with each call it makes into an
entry. The kernel keeps the words around the call. No entry overrides them.
A point that says nothing (`asks=None`) stays as it is and is counted as not said.

An entry that names its object by path: its owner loads it in one place and keeps the words there, `wrapped(point, Partner(code, load(path))).target`.

```python
ExtensionPoint("module.point", Type, asks=(Ask(...),), shown_by="module.data")
```

| Word | Values | Meaning |
|---|---|---|
| `attr` | the call's name | one `Ask` for each call the owner makes; read the code before typing it |
| `when` | `"save"`, `"page"`, `"job"` | in the asker's save, while a page is read, by a job |
| `writes` | `False`, `"locks"`, `True` | writes nothing; locks rows and writes nothing; writes in the asker's save |
| `fails` | `"refuse"`, `"leave_out"` | an unexpected fault stops the save; or that entry is left out (`instead=` is returned) |
| `refusals` | exception kinds | what an entry raises to say no, beside the kernel's own refusals |
| `shown_by` | a data object | what the entries give is read through that data. It says nothing of commands, portal, files or own pages |

A "no" (a `DomainError`, `ActionRefused`, a named refusal) passes on as it is.

## Say `absent` first

No point gets its words while `absent` is unsaid and its asker reads "nobody
there" as an answer (not held, none open, nobody may, nothing offline). Ask of
each: what does the asker do with nobody there, and is that safe for money and
access? Where it is not, say `absent` (or refuse in the asker) in the same
change as the words.

A point is also not worded `refuse` where its asker goes on after a fault.

## Refused at the start

- `leave_out` on a guard (a `Check`, or `absent` REFUSED or STILL_ASKED), or in a job.
- `leave_out` without `instead=`; in a save, an `instead` that reads as an answer
  (0, `False`, "", an empty list).
- `when="page"` with `writes=True`; a `shown_by` that names no data object.

## Enforced, and only listed

Enforced: the start checks; a call made from within a save's flush; a broken
guard answers "It could not be checked."; `leave_out` (said on the page, or a
line in the audit history under the point).

Only listed until `point_calls.REFUSING` names them, and shown in the register
as "said, only listed": a write or a row lock in a call said to do neither; a
fault of a `refuse` call that the asker caught and committed; `when` not matching
(a page call within a command, a job call outside one); a call no `Ask` names.

## One example of each kind

**Entries are data, or code read at start** (`party.openers`: where records are
and which rights they carry):

```python
ExtensionPoint(OPENERS_POINT, Opener, asks=())
```

**Told in the asker's save, and writes** (`party.contact_changed`):

```python
ExtensionPoint(CHANGED_POINT, ContactChanged,
               asks=(Ask("run", when="save", writes=True),))
```

**A guard** (`network_control.may_send`). Never left out:

```python
ExtensionPoint(desired.MAY_SEND, Check, absent=Absence.STILL_ASKED,
               asks=(Ask("ask", when="save"),))
```

**A partner with several calls** (`sales.line_work`): one `Ask` per method the
owner calls on the target; what reads says nothing about writing.

```python
ExtensionPoint(LINE_WORK_POINT, Partner, absent=Absence.STILL_ASKED,
               asks=(Ask("state", when="save"),
                     Ask("hold", when="save", writes=True)))
```

**A check that locks what it judged** (a balance, a stock row):

```python
Ask("ask", when="save", writes="locks")
```

**A part of a page that may be missing** (made-up names):

```python
ExtensionPoint("module.panels", Panel,
               asks=(Ask("lines", when="page", fails="leave_out", instead=()),),
               shown_by="module.panel_data")
```

**Asked by a job, one save for each entry** (made-up names):

```python
ExtensionPoint("module.sources", Source,
               asks=(Ask("collect", when="job", writes=True),))
```

A report at a point is data: `asks=()` and `shown_by` its data object.
