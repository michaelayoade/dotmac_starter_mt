# Changelog — dotmac-kernel

## New and Change work again where a module has its own command (unreleased, not run)

- Every such form answered "This did not work": the check of needed fields was
  given the module's command instead of the form's questions.
- `lists.PAGE_STATE`: the words a list's address keeps for the page (`page`,
  `sort`, `view`...). A `FilterSpec` of such a name is refused where it is
  declared; the filter of a column of such a name is called `<column>_is`.

## A record's versions page and the platform's Health page open (unreleased, not run)

- Both passed a page title beside the one on their `WebPage`, which `render`
  refuses: a 500 at every visit. `templating.titled(request, title)` gives a title
  only where the route declares none; for a function that draws a declared page
  and also answers the press on it. The record's name stays in the page's heading.

## A lost main key has its way out again (unreleased, not tested)

- `reset-lost` refused for every application whose `signing.keys` was left, with
  "still opens secrets", also where no signing key was ever stored (since the
  signing folder came). It now refuses for that file only while a signing key is
  stored under a recorded key, names it, and says what losing it means and that
  the file must be moved away first. The three other files count as before.

## Whose database it is (unreleased, not tested)

- `app_keys.other_application(db, name)`: why the application of that name may not
  use a database, from the name its keys were recorded for. `start_check.run`
  and `start_refusal` take `application`, the name an image says of itself, and
  refuse another application's database before anything else, so that no upgrade
  is advised for it. Before, only the name in the server's file was compared.

## An application of many routers starts, and a failed start says why (unreleased, not run)

- FastAPI puts a lifespan around the last for every included router, so an app of
  a few hundred routers stopped at its start with `RecursionError`. `create_app`
  now runs them one after another: same order, same stop order.
- An error line whose text is hidden carries the type and places of the exception
  being handled, as uvicorn's line of a failed start is. Words as before: only
  those of a `StartRefused`.
- `BRAND_APP_URL` is no longer called ignored when a brand source is set: it is
  the installation's own address either way.

## `0082_keys_name_the_company` (unreleased, not run)

- `auth_push_addresses` names a sign-in with its company, and `auth_sessions` is
  unique by (`tenant_id`, `id`) for it; the ended grants are unique by the grant
  within the company. Before, a key alone could reach another company's row.
  Nothing is copied or filled in.

## A field added inside a request's lines (unreleased, not tested)

- D-2558: `at_default_left_out` holds for every class a command's value holds, so a
  request of before `Line.as_settled`, sent again, is the same request.

## The accounts a settled document used (unreleased, not tested)

- `booked_accounts`: the account each role line of a booked document went to, by
  role and keys, equal amounts included. None where it can't be told.
- `Line.as_settled`: the line asks for the account its `settles` document used,
  whatever its role is set to today. Without the word nothing changes.
- `kept_lines` reads the lines of a kept entry.

## A module's own account for a role hears the line's keys (unreleased, not tested)

- `RoleAccount` takes a third argument, the line's keys, so that a record of the
  module (an expense category) can name the account. Every function given to
  `declare_role_account` must take it.

## What was taken back before it was sent (unreleased, not tested)

- D-2505: `ended_before_sent` gives what was kept and taken back again before it
  went anywhere, for books that begin here; `kept_not_sent`, which totals to other
  applications go by, still leaves it out. A module with its own list gives them by
  a third argument of `keeps_own`. A `KeptOrder` says when it was entered and when
  its taking back was.

## A need holds while its owner adds a column (unreleased, not run)

- D-2580: the checks of `outbox_relay.v1`, `tenant_scope_catalog.v1`,
  `idempotency_ledger.v1`, `platform_audit_log.v1`, `tenant_audit_log.v1`,
  `tenant_settings.v1` and `tenant_feature_flags.v1` refused any column more than
  the promise names, so 0079 (`from_a_file`) stopped every module that came after
  it. A later column passes when it may be empty or fills itself; one that every
  writer by the promise would fail on is refused. Missing columns, types,
  lengths, defaults, keys, checks, row security and rights are as exact as before.

## What a deployment asks of an application (unreleased, not tested)

- D-2515: `python -m dotmac_kernel.migrations.release_facts <alembic.ini>` prints
  the order of its versions; a step that leaves the previous version able to run
  says `previous_version_can_run = True`, and silence means no.
  `python -m dotmac_kernel.deploy_checks` makes the page checks of a deploy.

## An application names itself before its modules' points (unreleased, not tested)

- D-2502: `create_app` installs the host application before the modules'
  contributions, as the job runner does, so a point may use the name.

## Every program of an application says its name by one rule (unreleased, not tested)

- D-2540: `source_applications.declare_application` is the web start's own rule
  (`SOURCE_APPLICATION`, else the assembly's name), now also for a server
  command, through `declare_command_application`. That one refuses, before its
  first statement, a command that can't be named. What the web start records is
  unchanged.
- `app_factory.prepare_command`: what a server command needs of its application
  before its first session (name, history words, rights, setting defaults, its
  own database). `scripts/command_application.py` refuses a program that writes
  history and never says its name.
- D-2546: `dotmac-app-key` follows the same rule: `SOURCE_APPLICATION`, else the
  composition named with `--load`, else `DOTMAC_APP_NAME`.
- D-2544: `confirm-restore` and `detach-copy` no longer stop at a waiting message
  where the application's short name holds a dash.
- D-2564: `removal.composition_refusal`: why a composition and a database don't
  belong together, both ways, for a command without a start check.
- D-2562: a key file that isn't text is refused in words, like any other
  unusable one.

## Open work holds the link that ends it (unreleased, not tested)

- D-2518, D-2520: `OpenWork(ended_by=...)` names the point whose givers end it.
  While such a row stands they are not switched off alone, and a start that
  leaves the module on leaves them on with it.

## A record with a checksum is published whole (unreleased, not tested)

- D-2477: a declaration says what a record's checksum covers (`sealed`); a list
  that leaves a word of it out is refused when the application starts.

## An amount's currency is a Currency (unreleased, not tested)

- D-2469: `Money` given a currency code as text says so (`MoneyError`), where it
  ended in an AttributeError. Nothing is looked up or converted.

## A question may open with what a module answers (unreleased, not tested)

- An action's `start` may give `(ctx, record)` for a value, and may name the
  reason box (`why`) of an action that asks one. Only the form's presser sees it.

## A link may say what it lets out of the modules it joins (unreleased, not tested)

- D-2286: `lets_see` of a link names fields of its own records or of a module it
  joins. Every earlier refusal holds, and a joined module that holds staff's pay
  lets nothing out. A module that is no link still names only its own.

## Rules stay off the ways to pay (unreleased, not tested)

- No rule writes a table whose name holds `payment_choice`
  (`invoice_payment_choices` is billing's now).

## Three more words for who sees (unreleased, not tested)

- `shown` also takes `asker:<name>,<name>`, `outsider:<kind>,...` (alone or after the
  askers with `;`) and `entry_right`. Several askers and an outsider are checked
  at start; `entry_right` needs a point whose `names` says a right. A single
  asker's name must now be written `module.name` (no wildcard). They grant
  nothing.

## No published list without a restore mark (unreleased, not tested)

- D-2406: `app_keys.feed_state` and `file_mark`. `publish_router` uses
  `feed_state` where no module bound a mark, so an application without
  Integration sends its mark and serves no list before a restore is confirmed.
  Its changes and summary answer 503 also where `restore.mark` can't be read.
- "After a restore" on App health says so. `publish` and `ensure` write no mark
  for an existing installation: `pause`, then `confirm-restore`, does.
- D-2415: `confirm-restore --apply` of a real restore always writes a new
  `restore.mark`, so a restore by hand is noticed by the applications reading
  the lists. A precaution keeps its mark.

## A forgotten migration binding stops the migration (unreleased, not tested)

- `prerequisites.refuse_no_bindings` and `refuse_unbound_partners`, called by
  `alembic/env.py`; `is_bound` remembers what it was asked;
  `PrerequisiteSpec.owner` names the module that supplies an effect.

## `one_time_links.still_fits` (unreleased, not tested)

- Asked again behind the person's lock, so of two password links used at once
  one works.

## `0081_platform_first_link`: platform_api may make a password link (unreleased, not tested)

- Widens the `platform_api` login: SELECT, INSERT and UPDATE of `superseded_at`
  and `updated_at` on `public.one_time_links`, so the first administrator can be
  made on PostgreSQL. No DELETE; it cannot use a link up.

## The kernel's own migration bindings (unreleased, not tested)

- `prerequisites.KERNEL_LINEAGE_BINDINGS`: moved unchanged from the reference
  application.

## A worked-out preview may name the records it is about (unreleased, not tested)

- `lists.Worked.bound`: ids sealed with what was shown, never shown. A press
  answered about other records shows the new answer and saves nothing. Empty
  by default, so every other preview's seal is as before.

## A field added to a command later keeps old keys (unreleased, not tested)

- A value class may name `at_default_left_out`: those fields are not part of a request's fingerprint while at their default.

## A right command is not refused for a helper's type (unreleased, not tested)

- Only the declaration's own parts name the input's class; a helper's goes to "not
  seen". The refusal names the function and says what to do.

## A name lock taken late is never waited for (unreleased, not tested)

- A command under no root that runs after rows are held tries its name and
  refuses when it is held.

## A command that can't work is refused when it is declared (unreleased, not tested)

- D-2144 to D-2146: `Command` refuses a part that asks for the session with no
  root and no `no_root`, a reversal or `needs_reason` whose input lacks `day` or
  `reason`, a column the record lacks, and job-only with person-only. An app
  with such a command no longer loads (`command_reading`).

## A lock of one's own is no way round a root (unreleased, not tested)

- D-2187: `scripts/command_guards.py` finds a `no_root` command writing a table that
  a rooted command writes.

## An empty lock does not pass (unreleased, not tested)

- D-2187: `NoRoot.keys` is read once, and `rows` needs a row, not only a model.

## A command without a root may say what it locks and read (unreleased, not tested)

- **Widening** of the road's guard: `Command.no_root = NoRoot(reason, keys=,
  rows=)` gives such a command `Locked.session()`. Refused beside a root,
  without a reason or without a lock. Every other command without a root is
  refused as before. `keys` are advisory transaction locks per company, taken
  before any row, also by `run_together` (D-2144, D-2145).

## Left-out records are not read as nothing (unreleased, not tested)

- D-1970: `module_choice.left_out_holding` tells a release that left a module
  out from a module never here; `OpenWork.named_by` names the first five open
  rows in the refusals. Without the module's row in the database (never
  recorded by an upgrade), its schema being there counts as kept.

## Test kit: work over several transactions can be cut (unreleased, not tested)

- `testing.money_checks.broken_between` cuts a job after a transaction, or at a
  write of one, with `Cut`, which no `except Exception` catches.

## Test kit: the money comparison reads every money module (unreleased, not tested)

- `testing.money_checks.money_rows` compares the schema of every module that
  says it keeps money, not a list of eight (`money_schemas`).

## A field that checks whoever saves its page (unreleased, not tested)

- `SettingsField.guards`: changed with `settings_admin.manage`, not the page's
  right (D-2032). Not together with `manage` or `shown="system"`.

## A stand-in's refusal cannot be swallowed (unreleased, not tested)

- D-1926: `CalledWrongly` is a `BaseException`, no longer an `AssertionError`.

## A mistyped running status is refused (unreleased, not tested)

- D-1910: also for a kind without steps, where the status column names its
  values. **Narrowing:** such a kind no longer loads.

## Test kit: the name of a throwaway copy is the kernel's (unreleased, not tested)

- `app_keys`: `CLONE_PREFIX`, `CLONE_NAME` and `throwaway_name(name)`. The kit's
  template databases take the pattern from there.

## Test kit: the relationship cases ask what is declared (unreleased, not tested)

- A refused target must name the column or one of its keys. The counter-proof
  drops the key in an undone transaction and lets the checks of the save pass;
  it must then stop on the case's own verdict.
- A removal is expected as the column declares it: the record stays, goes with
  the other, or has its link emptied.
- An entry, check or report whose name holds a dot reaches its own cases, not
  the cases of a module's added fields. Cases that only read a declaration back
  are `:declared-on` and `:declared-off`.
- A guard that is still asked while its module is off, and a handler declared
  `even_off`, are not faulted for it.
- `before_drop` runs before a filled test database is dropped.

## Test kit: cases that could pass, and no more (unreleased, not tested)

- Relationship cases make their records as the kind cases do. A list whose
  column New doesn't offer has no case.
- The server's owner tries a removal in a transaction that is undone.
  `never_removed` names a table a trigger lets no row of go; `removal_unjudged`
  says why a removal has no case.
- A counter-proof takes a key only from a throwaway test database
  (`CLONE_PREFIX`), and only with the owner said by `use_owner`: no variable of
  the environment is read.
- A list proves `list`, not G3.
- `testing.compositions`: a link listed as a module brings what it joins.

## Test kit: what a run proves about relationships (unreleased, not tested)

- `testing.case_results`: with `DOTMAC_CASE_RESULTS=<file>` a run writes one
  entry per relationship case. `own_case` declares a module's own case as an
  object.

## The set list of the test kit (unreleased, not tested)

- `testing.compositions`: `does_not_apply` marks a set with something left out that always stays on. `not_runnable` and `places` are gone: every set is made from the application's own expressions, so a manifest needs no file of its own.

## A stand-in's refusal cannot be swallowed (unreleased, not tested)

- D-1926: `CalledWrongly` is a `BaseException`, no longer an `AssertionError`.

## A mistyped running status is refused (unreleased, not tested)

- D-1910: also for a kind without steps, where the status column names its
  values. **Narrowing:** such a kind no longer loads.

## Record buttons take the id they are handed (unreleased, not tested)

- D-1907: these ended in an error at every press: set a place's region and join two regions. No check, right or amount changes.

## A changed password can be told (unreleased, not tested)

- The account notice "The password of your account was changed".

## Moving a sign-in address asks your own code (unreleased, not tested)

- D-789: the person and company edit page has the box "Your authenticator code", needed only where the address is one somebody signs in with. NARROWING: who manages users needs a code of their own; without a second step set up they cannot move such an address. Unused links of that person end with the move.

## Record buttons take the id they are handed (unreleased, not tested)

- D-1907: these ended in an error at every press: set a place's region and join two regions. No check, right or amount changes.

## What makes these records (unreleased, not tested)

- `booking_order` and `machine_credential` declare `made_by=`; `staff_sign_in_connection` and
  `company_domain` say in words what makes them. The domain's ending no longer says
  it is set at installation (D-1934).
  Declarations only: no right, road or write changes.

## A maker the register can't name is said by hand (unreleased, not tested)

- `kind()` takes `made_note=`: refused beside `made_by=` and when only spaces.
  It permits nothing; nothing at run time reads it.
- The lifecycle register takes a function for `made_by=` that is only handed on,
  and a method whose class is made or handed on (a widening of that check).

## The role says what makes it (unreleased, not tested)

- `access_admin.role` declares `made_by=`: the five kernel functions that
  build a role. A declaration only: no New, no right and no road changes.

## A stand-in in a test keeps the real signature (unreleased, not tested)

- `dotmac_kernel.testing.stand_ins.stand_in(real, answer)`: a case's own body,
  refusing every call the real function would refuse (`CalledWrongly`).

## confirm-restore names the numbering answer (unreleased, not tested)

- D-1902: where the last numbers weren't read, the dry run says that Document
  numbering is answered first, and no longer that each series jumps by itself.

## After a restore: the table of restores is declared and its writes are seen (unreleased, not tested)

- `app_restores` says what writes it and when its rows go (`table_words.say`).
  The server command writes it through its own session (`command_session`), so
  the write rules see it. Same rows, same transaction.

## After a restore: numbers count as read only for the database they were read for (unreleased, not tested)

- D-1887: a pause trusts `restore.numbers.json` only where its `read_for` is this
  database's tag.

## After a restore: the confirm says when to move a series by hand (unreleased, not tested)

- D-1795: where the numbers weren't read, `confirm-restore` says to move a
  series first if more documents went out since the backup than the jump.

## What was restored is kept (unreleased, not tested)

- D-1795, D-1666: table `app_restores` (step 0080): a row per restore with the
  backup's time, the pause, the confirm, the highest numbers the restore tool
  read, and how often that backup was put back. `app_keys.last_restore`,
  `restores`, `restore_numbers`, `platform_restore_numbers`; prerequisite
  `app_restores.v1`. A pause over data that wasn't put back says so in its mark
  and leaves no row, and `pause` says so. `detach-copy` empties the table. The
  confirm's dry run names what isn't known and says whether document numbers
  go on or jump.

## The request open for who holds it is listed (unreleased, not tested)

- D-1891: where an audience's own declaration names whose a record is by a column that is no parent, that decides; who sees the parent says nothing more. Only `customers.place_change` is declared so. WIDENING: an installer and our own technician see the number and status of the request open for them, and may say what is wrong; never the customer or the address. NARROWING: none.

## Refused addresses, redirects and a settable wait (unreleased, not tested)

- The wait before the relay closes an event nobody listens to is the setting
  `relay.unheard_event_wait_days` (1 to 365, one by default), beside the
  retention on the platform's Modules page. Widening: it can be changed;
  never below one day.
- The export catalogue names `NOBODY`, `close_unheard` and
  `unheard_event_types`, added with the change before.

## Calls the type check could not follow, and presses (unreleased, not tested)

- The kind kit looks for the create route among API routes. No change.
- The worker's metrics server says the types wsgiref gives it. No change.
- The relay asks a transport whether it takes held events before it gives it one; one that can't fails as before (deferred and counted).
- A versioned list's totals ask the reader the class the list chose it by. No change.
- `existing` says it takes a model class and returns that class. No change.
- The database error cleaner asks an error for `diag` by its type; without it the text is cut to class and state, as before.
- `GuardedReader`, `FiguringReader`, `FilteringReader` (datasets). `read_data` of data whose reader can't say who may read it gives nothing (it ended in an error). A box of another audience is checked against what the data itself declares, also with a hand-written reader. Narrowing and widening of rights: none.
- `audited` and `copy_of` say they take a declarative model. No change.
- A mark on a route function is written into its `__dict__`; read as before. No change.
- The `Ledger` protocol says `posting_day`, which accounting already gave; `OrderKeeper.book` takes it too. Widening: the keeper accepts it. Narrowing: none.

## A changed password can be told (unreleased, not tested)

- The account notice "The password of your account was changed".

## Moving a sign-in address asks your own code (unreleased, not tested)

- D-789: the person and company edit page has the box "Your authenticator code", needed only where the address is one somebody signs in with. NARROWING: who manages users needs a code of their own; without a second step set up they cannot move such an address. Unused links of that person end with the move.

## The request open for who holds it is listed (unreleased, not tested)

- D-1891: where an audience's own declaration names whose a record is by a column that is no parent, that decides; who sees the parent says nothing more. Only `customers.place_change` is declared so. WIDENING: an installer and our own technician see the number and status of the request open for them, and may say what is wrong; never the customer or the address. NARROWING: none.

## A right password is no try (unreleased, not tested)

- A right password clears the account's tries from that address (sign-in page,
  API, portals, platform). WIDENING: only wrong tries add up to a wait there.
  The budget from all addresses still counts every try.

## The role says what makes it (unreleased, not tested)

- `access_admin.role` declares `made_by=`: the five kernel functions that
  build a role. A declaration only: no New, no right and no road changes.

## Links of page templates are checked (unreleased, not tested)

- `scripts/template_routes.py`: every link and form of a page template, and every address written in a module, leads to a route that is there, with its arguments and method. Four templates that no page draws any more (`admin/rbac/`), with links to pages that are gone, are taken out. No page changes.

## The relay closes events nobody listens to (unreleased, not tested)

- D-1893: a pending event of a declared type that no installed module (running
  or switched off), nor the application, hears and no consumer claims is closed
  a day after it is due: status `dead`, `closed: nobody listens to this`. The
  row is kept and isn't counted as left by a person. Narrowing: a listener that
  comes later gets no old events; a module that needs the past fills itself in.
  Listened, claimed and undeclared types wait as before. The platform outbox is
  not touched.

## Events nobody listens to no longer show a stopped relay (unreleased, not tested)

- D-1892: the health page's "waiting" line and the relay's oldest-pending age
  leave out declared event types that no running module nor the application
  hears and no consumer claims. Narrowing: those are no longer counted or
  alarmed. Listened, claimed and undeclared types count as before.

## Fact-following statuses retain running work (unreleased, not tested)

- D-1459: moved_by_facts accepts running statuses, preserving module-removal
  protection for fact-following kinds. The default remains empty.

## A filled role or job can be changed (unreleased, not tested)

- D-1853: on a change form a choice whose list comes from the box itself (the
  roles; the other application's job) was left out once it held something.
  Widening: a policy rule's role and a material request's job of the other
  application can be changed and taken out again. A role that no longer exists,
  and the job without a connection or for anyone but staff, stay kept as before.
  Narrowing: none.

## No file button where a file would hold no column (unreleased, not tested)

- D-1858: a declared list none of whose columns is marked for a file has no Export (168 of them, over data with no field marked for a file). NARROWING: the button and its route, which only ever answered "this file would hold no column". Which should have a file is their owner's, by marking fields.

## A link to another module's record finds it (unreleased, not tested)

- D-1850: a link declared before its module was imported said `module.kind` and showed nothing; looked up it finds that kind's data. WIDENING: those links, and the boxes of the same references, show and offer what the person's own rights give of billing accounts, invoices and payment arrangements.

## Lists open for who holds only the narrower right (unreleased, not tested)

- D-1855: an owner's `own` and `barred` condition may ask a sub-question or a `WITH` (a tree of records); what stands inside is still walked, so written SQL stays refused. Fields, filters and joins are as strict. People and companies, doubles, appraisals, goals, plans and scorecards were refused to everybody without the see-all right.
- D-1856: `replace` and `current_date` are known row functions, everywhere; a bank statement's lines were refused without the right to private payments.

## A customer's choice box names records by their words (unreleased, not tested)

- D-1848: for who isn't staff a record is named, and searched by name, by the title fields given to them; a title with a field that stays with staff (an address's area) no longer refuses the box. With none given it is refused as before. WIDENING: those boxes open, without the field. Staff unchanged.

## A filter by keys may name its values (unreleased, not tested)

- `among(choices=)`: the values it takes, offered and kept in the audit line as a fixed list's are.

## Addresses, place changes and quote lines are no longer empty outside (unreleased, not tested)

- D-1843: for who isn't staff a parent record is seen through the data objects shown to their audience, at least one, not through staff's own lists too. WIDENING: a customer reads their addresses, their changes of place and the lines of their quote, and may add under those two records. A change of place for installers and own staff stays empty: it is theirs by holding it, which no declaration can say yet.

## The list under a record a person is shown (unreleased, not tested)

- D-1847: `DatasetQuery.under`: for who isn't staff, the records whose own declared parent is that record. The reader takes the column from the declaration; it is no field, filter or order of the question, and the parent must be one they see. WIDENING: the portal's record pages draw the lists under them.

## A name of data nobody declares is refused (unreleased, not tested)

- D-1799: `read_data` asks on the list road, and `read_data` and `seen_records`
  raise for a name its running module doesn't declare.

## A printed day is the company's (unreleased, not tested)

- D-1880, D-1881: a day printed or taken from a stored moment is the company's
  (was world time). Ahead of world time, from 23:00 to 00:00 world time, it now
  says the next day. Files and records already made stay as they are.
- `report_totals` fills the company's day and zone before it runs.

## After the money reading of the company's day (unreleased, not tested)

- A condition of open work takes no value (`OpenWork` refuses a bound name).
- Money tables and open rows are counted as before the company-day change.
- `company_day` reads a moment without a zone as world time.
- A dataset field may use `timezone` (a moment's day in the company's zone). The
  inventory movement list does since the company-day change, and the example
  application did not start without this. A widening: one value per row.

## A list asks the company's day (unreleased, not tested)

- D-1874: `company_today()` and `company_zone_name()` for conditions and columns
  built with no session; the dataset reader fills them (`for_company`, also for
  a statement a module runs itself). Unfilled, a statement does not run.
  Nothing is set per database session.
- Wider: `timezone` is among the row functions a declaration may use.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _condition, _open_in,
  _over, _sealed, _today, find, money_checks.py, retired_name, run. In a
  company ahead of world time, between midnight and one o'clock: a date of
  today is taken where it was refused as later than today (wider), and what
  ended yesterday counts as ended (narrower). Stored moments and days already
  stored stay as they are.
- D-1875: a half is rounded up, by the kernel's one rule, in: day_rate. Only
  new figures; none already agreed, stored or posted changes.

## The portal's lists and record pages open (unreleased, not tested)

- D-1797: a question of anyone but staff that names no road is held field by
  field to what is given to them, not refused. A list may be ordered by a field
  they are not given; its value stays a fingerprint in the cursor, and no other
  order by such a field is taken. Staff roads are unchanged.

## Health says which files the backup does not hold (unreleased, not tested)

- D-1671: the backups section shows the backup tool's sentence on files.
- **N5:** a dataset with files in no backup of ours is never shown as working.
- A status file without `files`, from an older checker, reads as before.

## Actions that always ended in an error (unreleased, not tested)

- D-1810: security notices read a held address by its name.
- D-1811: a preview that lists changed fields no longer ends in an error.

## The net under the needs reads a step's report mark (unreleased, not tested)

- D-1808: the net asked a declared action for a mark only the module's `Step`
  has. The error was caught, so during every such press no write rule was
  listed. The net skips a report's own run only, never a person's press of the
  same step.

## Change forms draw again; an action shows what it says (unreleased, not tested)

- D-1809: every record's change form ended in an error. The line that draws an
  action's `shows` stood in the change form; it now stands in the action's form,
  where those lines appear for the first time.

## Health says which files the backup does not hold (unreleased, not tested)

- D-1671: the backups section shows the backup tool's sentence on files.
- **N5:** a dataset with files in no backup of ours is never shown as working.
- A status file without `files`, from an older checker, reads as before.

## A confirm lifts only the pause it saw (unreleased, not tested)

- A pause begun while `confirm-restore --apply` runs is refused, not lifted.

## A confirm that saves twice records what the first save ended (unreleased, not tested)

- A new audit action `app_key.restore_settled` with the numbers and answers;
  `app_key.restore_confirmed` says `lifted`.

## After a restore, links taken back are named (unreleased, not tested)

- The confirm and App health say that links to one record which were taken back
  work again.

## A pause that came in a backup is not this database's (unreleased, not tested)

- D-1624: the pause mark names its database. On another one `pause` and
  `ensure` begin a new pause and `confirm-restore` refuses until then.

## A confirm never leaves the restore mark ahead of the database (unreleased, not tested)

- `confirm-restore --apply` commits before it writes `restore.mark`; if the file
  can't be written the application stays paused and the command is run again.

## The restore commands take any application name of ours (unreleased, not tested)

- D-1653: a hyphen is an underscore in the audit; a name the audit can't take
  is refused in words before anything is written.

## After a restore, bank files taken since the backup are named (unreleased, not tested)

- D-1628: App health and the `confirm-restore` dry run say they are not known.

## Sentences at the load of a file (unreleased, not tested)

- `resource(file_notes=...)`, empty by default.

## What a file must give is a need (unreleased, not tested)

- `must(name, at="file")`; `needs.file_fields`. `resource(file_needs=)` is gone (never released).

## A document ends by its own step (unreleased, not tested)

- `taken_back.ended_by_step`; `TakenBack.draft` and `.step`.

## A take-back gives its reason (unreleased, not tested)

- `TakenBack.back` takes the reason the person typed.

## A moment still to come is ordinary work (unreleased, not tested)

- `file_origin.planned_for_later`; `ScheduledRule.right`.

## A whole document from a file (unreleased, not tested)

- `whole_file` may answer `FileTaken` (what the document is made as); `resource(..., file_asks=)` are questions only a file answers.
- A file must give what the kind says it needs (`must(..., at="file")`).

- `resource(..., whole_file=)` with `FileRefusal`: what a record and its lines show only together, asked before an import saves them.

## A record from a file starts nothing by itself (unreleased, not tested)

- D-1669: `file_origin`; the outbox row keeps the mark (`from_a_file`, step `0079_outbox_from_a_file`) and the relay gives it back to what delivers.
- `automation_port.scheduled_rules` / `offer_scheduled_rules` replace `rules_on`: a load asks only about rules that run by the clock.
- A held event's delivery carries the mark too.

## A record box not shown keeps what it holds (unreleased, not tested)

- D-1744: `run_action(kept=)`; the API, imports and automations pass none.

## A change shown before it is done never reads a stored reference (unreleased, not tested)

- D-1759: a record named by a computed column is headed by that name.

## A record named by a computed column, refused and searched (unreleased, not tested)

The "retired" refusal says that column as the person reads it;
`query_dataset(named_search=)` and `resource(named_search=)`.

## A computed column may name a record (unreleased, not tested)

`resource(named_as=)`, `Dataset.shown_as`: chips, boxes, the record's heading
and an outsider's choice of account say that column; the title stays for order
and search (D-1743).

## A field that names a questionnaire (unreleased, not tested)

`record_forms.chosen_questionnaire(model, column)`: its box is a choice of the
declared questionnaires (`RecordFormsRoad.listed`); `questionnaire_exists(code)`
is for the owner's own check.

## Who may answer a questionnaire about a record (unreleased, not tested)

D-1791. `outside_forms=` is now `asked_forms={audience: AskedOf(statuses, of,
again=False)}`, and `STAFF` may be asked. `asked_about`, `answer_form` and
`staff_context` take staff the portal's road; `RecordFormsRoad` gains
`sent(ctx, key)`. A record that takes no answers now, or has been answered, is
refused with a sentence; the same person's repeated press is "saved".

## Every record page has a link (unreleased, not tested)

D-1762: a resource says its page's address whether or not its kind has a map,
and the start names a record page that has none.

## The kit says the word of a refused import row (unreleased, not tested)

- D-1812: it read a `code` a refused row does not have.

## The test kit makes a record of more kinds (unreleased, not tested)

- `testing.samples`: `make_record(..., by_maker=True)` makes each link with that
  kind's own rights (off unless asked); `way_of` and `cannot_make` say how a
  kind is made; new `new_is`, `new_by`, `press_new`, `own_person`,
  `kit_sample`, `head_of`; `rights_of_kind` lives here.
- `testing.kind_conformance`: change cases use any box that takes another value;
  a road starts at the status the made record has; the locked action case no
  longer stops with a TypeError.
- `testing.kind_conformance`: a `screen_only` kind is asked for no API road and
  has a case that it serves none; in the other-organisation case the press and
  the row rule are reached, and only the product's own refusals count.
- `testing.samples`: new `born_apart`, for a line its head's New does not make.

## The test kit presses a job's step as the job (unreleased, not tested)

- `testing.kind_conformance`: a `job_only` step is taken by the module's job
  that declares its right; a person is asserted to be neither offered it nor
  let through. New `PermissionCatalogue.jobs_holding`.

## A record with an empty box can be changed (unreleased, not tested)

- D-1793: a change form no longer demands a text whose own first value is
  nothing (`""`). Emptied, `""` is written, as New already allows.
- `text(..., kept_filled=True)`: New may leave it to whatever fills it, a change
  doesn't empty it, on any road. `must()` is judged as before.
- Widening: the holders of a kind's change right may empty accounting layout
  `pack`, statement line `from_code` and `to_code`, lesson `part` and `body_md`,
  watched device `interfaces`, lead field match `form_ref`, return layout
  `taxpayer_ref` (still needed where `filing_every` is set), the ticket
  settings' four return words, and complaint class group code and name.

## A step taken inside another command (unreleased, not tested)

- A job's step another command takes can say so: `action(..., job_only=True,
  inside=("package.module:function",))`. It gives no right and opens no road; the
  lifecycle register checks the name and lists it (D-1789, part; not tested).

## The installation says where its own mail goes (unreleased, not tested)

- `OWN_MAIL_REACHES_NOBODY` (`yes` or `no`), read by `resolve_own_mail`: refused
  in production; `ProductAssemblySpec.own_mail_reaches_nobody` is `bool | None`
  and True there opens nothing for a whole app.
- `parts_disagree()`: something said not production while the process counts as
  production (D-1573).
- `outward` names the application's own mail in `said_test` when it is said.

## Mail ended by a restore or a copy is erased too (unreleased, not tested)

- D-1575: `confirm-restore` and `detach-copy` end waiting messages through
  `settle_dispatch`, so each has its end time.

## An action of the list may make no record (unreleased, not tested)

`record_kind.action(opens=False)`: only with `on="list"` and without `how=`.

## Nobody could be reached (unreleased, not tested)

`notice_road.notice_unreached_since`: when the first message under a key prefix
failed, where none was handed over or still waits.

## One answer to "does this reach real people" (unreleased, not tested)

- N2: `channels.outward(db, tenant)`: connections and the application's own
  mail. `ProductAssemblySpec.own_mail_reaches_nobody` (silence: it reaches).
- Of several parts the strictest answer wins: production, and mail.

## Waiting mail after a restore or a copy (unreleased, not tested)

- D-1555: `confirm-restore` and `detach-copy` end messages still waiting
  (dead, `communication.dispatch.outcome_unknown`).

## No invitation to a shut portal; step 0078 and the stored default (unreleased, not tested)

- `portal_auth.invite` refuses `portal_shut`.
- `0078_customer_portal_kept` removes the platform row "open" an earlier start stored, and writes
  nothing where the platform says shut.

## A menu entry may follow a setting (unreleased, not tested)

- `WebNavItem.shown_when`: a yes/no setting; off for the company, the entry is not shown.

## All outside portals start shut (unreleased, not tested)

- The customers' portal default is off. Step `0078_customer_portal_kept` writes "open" for each
  organisation with an active customer sign-in and no choice of its own.

## What another module's box may choose (unreleased, not tested)

- `data(elsewhere=)` and `resource(elsewhere=)`: a condition on the data's own table for boxes of other modules' records; `barred` is asked there with no right held. `DatasetQuery.chooses_for` says whose box asks.

## A form writer never writes the status (unreleased, not tested)

`audit_record.write_fields(model, row, values)`: a form's values onto a record,
refused where they name its status. In place of a loop of `setattr`.

## A column a form asks and no page reads out (unreleased, not tested)

- `doctype_resource.resource(..., form_only=)`: the column is on no list or
  record page, also not by picking it; forms and filters keep it (D-1634).

## A module names the surface of its record pages (unreleased, not tested)

- `module_manifest(..., resource_surface=)`, "staff" where it is not said.

## A setting chosen from a list asked of the database (unreleased, not tested)

`SettingSpec.choices`: the settings page draws the choice; `write_check` is what
refuses a value.

## Ending things at a switch-off (unreleased, not tested)

- `module_choice.on_switching_off` is called by the Modules page once the choice
  is saved; a failure is logged and refuses nothing. The page says what a
  switched-off module still owes (D-1613).

## Where a message's text goes (unreleased, not tested)

`channels.text_place` and `install_text_place`: whether a text is sent as written,
on one line of a template, or not at all.

## The sample kit makes up no id and no choice of a live list (unreleased, not tested)

`testing.samples.values_for` typed "Sample n" into a `reference` and into a box
that chooses from a live list (a job of the other application), which a save
refuses. Such a box now stays empty where it is optional and takes what the
form opens with; where it is required, `NoSample` says so: a walk or a sample
gives it. Test support only (D-1642, D-1643).

## A test expects a refusal by its sentence (unreleased, not tested)

`testing.commands.refused_saying(words)`: test support only (D-1619).

## A stored file that is not there (unreleased, not tested)

- `RecordFilesRoad.not_here`; a published file that is not there answers 503 (D-1670).
- Setting `FILES_RESTORED_COPY_DIR`: a restored copy of the file storage, empty by default.

## A form writer never writes the status (unreleased, not tested)

`audit_record.write_fields(model, row, values)`: a form's values onto a record,
refused where they name its status. In place of a loop of `setattr`.

## A saved setting is never taken for a stored default (unreleased, not tested)

- A creating history line with no person, reason or request gets the reason "saved without a named person or reason".
- The Modules page's one-save-at-a-time lock no longer needs a stored row (PostgreSQL advisory lock).

## Since when a setting has held (unreleased, not tested)

- `settings_resolver.holds_since`: the last history line that changed what holds, a changed default's line included (D-1667). Given-up messages read it.
- `setting_default_changes.default_changed`: a migration step says what a changed default does to installations that run; `scripts/setting_defaults.py` with `docs/setting_defaults.json` finds one without it. A step run again writes its line once.

## Data that says it holds no money (unreleased, not tested)

`datasets.Dataset.holds_no_money`, off unless said; refused beside an amount (D-1717).

## A box that names a record works on every road (unreleased, not tested)

- D-1711: `create_app` installs the register of kinds
  (`records.install_record_register`); `run_target` and the bulk runner use it
  when their caller passes none. None installed: refused, as before. Only two
  boxes are of kind "record" among declared forms' roads ("New customer"'s area,
  the portal invite's person); every other is a choice and never needed it.
- D-1723: `api_context` asks the person's read of each installed kind, so a
  file's line that names a record is no longer refused for everybody.
- A retired record is refused by name on these roads too, as on the page.
- `deps.authorized_codes`: many rights with the person's rights read once;
  `authorize_party` asks it with one.

## Who says which connections reach real people (unreleased, not tested)

`channels.install_outward` / `outward_reader`: the integrator tells the kernel,
so that no module imports it for this.

## Whether this process is production, kept at start (unreleased, not tested)

D-1541: `config.keep_production` (`create_app`) and `config.in_production()`; a
process that kept none is production. The raw `ENVIRONMENT` word is not asked.

## A connection key names its application (unreleased, not tested)

- `machine_credentials.for_application` (step `0077_key_for_application`); `authenticate_machine` answers with that name and `MachinePrincipal.named`.
- A published list with `rows_for` or `left_out` now refuses (403) a key that names no application, on its changes, summary and files. Before, it answered such a key with nothing, or with everything.
- The rights a key for a connection may carry are those the composed routes declare (`machine_auth.key_rights`), no longer any right with a certain ending.

- Only enabled modules give a key its rights; installed ones are all checked.

## A rewording changes the name of a tax and nothing else (unreleased, not tested)

`booking.worded` refuses an owner's rewording of a kept entry that changes
anything but the value of a `tax_code_id` key.

## Where a message's text goes (unreleased, not tested)

`channels.text_place` and `install_text_place`: whether a text is sent as written,
on one line of a template, or not at all.

## A kept entry is worded again (unreleased, not tested)

`booking.rewords(owner, fn)` and `booking.worded(...)`: the module that made an
entry words it again when it is read later.

## A calculation takes no row lock (unreleased, not tested)

D-1496: `action_preview.work_out` takes `FOR UPDATE`/`FOR SHARE` off the statements of a
calculation; PostgreSQL refused them in its read-only savepoint. A command locks its own rows before
`confirm_worked`, as before.

## Further records for a composed part (unreleased, not tested)

`doctype_resource.with_resources(module, ...)`: records only some applications
compose, on the module's own staff pages.

## A block's reason only grows stronger (unreleased, not tested)

- `consent.suppress` replaces a weaker reason whatever the scope (D-1474). A
  block then set by hand takes that hand's `created_by` and time; what stood
  before is kept in its note. A marketing-only row widened to a full block takes
  the `created_by` and time of who blocks it now (not tested). Where a hand's
  block had been lifted, it takes the new reason too and keeps the hand's in the
  note (not tested).

## A day question may open with today (unreleased, not tested)

`doctype.TODAY` in `start=`.

## The API looks up what the pages do (unreleased, not tested)

- D-1476: a record's API also asks which right reads each kind of record, so a
  request is not refused that the page's form accepts. Nobody gains a right.

## A record's own history has a right of its own (unreleased, not tested)

- D-1468: `history_rights.TRAIL_RIGHT` is `audit_history.read_record`; a record's History
  section asks it. The History page, its file and a signature's evidence keep
  `audit_history.read`.

## Rights a page looks up (unreleased, not tested)

- D-1462: a reference said as `module.kind` before its module was imported also reads the kind's data (the ticket's invoice box).
- D-1462: a question that names a record by its kind alone (`party`) reads the kind's data, so its box is offered; the start check names a box whose record is no data at all.
- D-1453: the start check also reads the lists no resource covers, follows a `can` handed on, and judges by `page_codes`, which the workspace looks up with.
- D-1457: `private_records.private_rights()`: what a page that asks about private records looks up.
- D-1448: `record_kind(asks_rights=)` and `list_of(asks_rights=)`: codes a page looks up beside its own, so a command there isn't refused to who holds them (not tested).

All notable changes to the `dotmac-kernel` distribution. This package follows
[Semantic Versioning](https://semver.org); see `COMPATIBILITY.md` for the
public-surface stability policy. Pre-1.0 (`0.x`, incl. this alpha) the surface is
still settling — a `0.MINOR` bump may carry breaking changes, each called out
here.

## The files a published list sends (unreleased, not tested)

`RecordFilesRoad.sendable` and `.sent_read`.

## A page of one's own (unreleased, not tested)

- `dotmac_kernel.own_pages`: `OwnPage`, `OwnLine`, `OwnTick` for the portal's
  point `portal.own_page` (not tested).

## A hidden value another audience gives (unreleased, not tested)

- `OwnSecret` may say whether it is offered, why it is closed, what is held,
  a tick, and typed twice; `put` answering False tells nothing.

## Messages something waits for (unreleased, not tested)

- `NoticeDeclaration.may_opt_out` (D-1417; not tested).
## A move nobody presses names who makes it (unreleased, not tested)

**Breaking:** `moved_by_facts` needs `movers=`: for each status a move leads to, the functions that write it, as `package.module:function`. The status reader lists a write of such a status made anywhere else (D-1372).

## Jobs of the other application (unreleased, not tested)

- `other_work`: the port, what may be found, the seal of an answer and the form box of a job of another application (D-1361). `rate_limit.shared_over_limit`.

## The files a published list sends (unreleased, not tested)

`RecordFilesRoad.sendable` and `.sent_read`.

## What an action takes before its record (unreleased, not tested)

`record_actions.carried_by(..., first=)`: called before anything locks the record,
by the generated action and by `carry_out`; `record_actions.take_first` (D-1319).

## Our own technicians read why a step is refused (unreleased, not tested)

- **Widens, by name:** in the technician portal, an active person holding the Staff role
  reads a refused step's own sentence. Contractors, former colleagues, customers and
  resellers read the plain word, as before (D-1460).

## A stranger reads no reasons (unreleased, not tested)

On a declared open page an uncaught `ConflictError` or `BadRequestError` is
answered "That could not be done." with the code `conflict` or `bad_request`.

## The error class says who is spoken to (unreleased, not tested)

D-1356: `exceptions.SAID_TO_PEOPLE` names the refusals whose message a person
reads; steps, lists and forms read that one list. No behaviour changes.

D-1357: `str()` of a `LocalizedText` gives its words, not the program's text.

## What an action takes before its record (unreleased, not tested)

`record_actions.carried_by(..., first=)`: called before anything locks the record,
by the generated action and by `carry_out`; `record_actions.take_first` (D-1319).

## The customers' switches in two parts (unreleased, not tested)

The page "What people outside can do" shows what a signed-in customer may send
apart from the rest: one section had grown past 20 settings and the app did not
start. No switch, right or value changes.

## Wrong names stop the start (unreleased, not tested)

- `declared_names`; `ExtensionPoint(names=)`; `ModuleManifest(signals=)`: a
  followed signal must be declared by its owner. A record kind, right, data,
  signal, event or table that does not exist stops the start, all of them said
  at once.
- `doctype_resource.resource_named` raises on a wrong name.
- `person_now.holders` raises on a right that no module declares, instead of
  saying nobody holds it.
- A guard of a record's files (`files.record_access`) names the record they
  hang under; the second name of a kind whose page takes files stops the start.
- A command's own history line is written under the table's full name, so it
  is on the record's page again.
- `clear_by_key` asks `write_check` with the value that will hold, as a save
  does.

## A status nobody presses (unreleased, not tested)

`doctype.moved_by_facts(column, why, start=, moves=)`: a lifecycle without
actions. A record born in another status, or a change not declared, is refused
on every road; no command is asked and no right is added.

## The status of a kind with steps and no history (unreleased, not tested)

Judged on every road like a recorded one, and nothing is written about it: a
bare write, a birth in a later status and an `update()` or statement naming the
status are refused (`guard_steps`, `status_judged`). Inside `acting` only the
declared step passes, also where a command holds the table open.
A need asked at a step still holds in the status the job's own step also gives
(D-1279).

## A file with a published record (unreleased, not tested)

`ResourceScopes.file_read`, `SentFile` and `ResourceDeclaration.files` /
`file_bytes`: a list may name files, told only to a key with the file scope, and
answers each at `GET /api/v1/{resource}/{record_id}/files/{file_id}` (at most
20 MB, with its SHA-256). A list that declares none is as before.

## A refusal is said, not "something failed" (unreleased, not tested)

D-1330: an action with a kind (a record's own action or create form among them) says its owner's `ConflictError` or `BadRequestError` sentence, on one record and over many; before, it ended as an unexpected error. Faults stay a reference number.

## The test kit offers a day only where the page asks one (unreleased, not tested)

`testing.samples.record_action_boxes`: `day` only for a step that reverses; a step that books takes today.

## A file with a published record (unreleased, not tested)

`ResourceScopes.file_read`, `SentFile` and `ResourceDeclaration.files` /
`file_bytes`: a list may name files, told only to a key with the file scope, and
answers each at `GET /api/v1/{resource}/{record_id}/files/{file_id}` (at most
20 MB, with its SHA-256). A list that declares none is as before.

## The point that fills a row's right (unreleased, not tested)

- A kind with `row_right` can name the one point that fills it (`row_right_from`);
  the start check then asks nothing of its module's other points (not tested).

## Private records on other roads (unreleased, not tested)

`private_records`: one question for other roads, may this viewer know this record;
`query_dataset(known_only=)`; `pointing_at` answers one marker and no count where a
hidden record points; a refused removal then says to ask a super administrator.

## A merge gives nobody access (unreleased, not tested)

`portal_auth.access_lacked`; `merge_access` no longer moves a working sign-in and
returns the ids it changed. `party_held` sees more person column names.

## Areas on the map (unreleased, not tested)

## Areas on the map (unreleased, not tested)

- `doctype.map_area`: a kept area (pieces of points) drawn as a map layer.

## A module may refuse how long its link lasts (unreleased, not tested)

- `LinkPurpose(lasts_check=...)`: the save check of the purpose's days setting.

## Areas on the map (unreleased, not tested)

- `doctype.map_area`: a kept area (pieces of points) drawn as a map layer.

## A portal question can be answered and taken back (unreleased, not tested)

- The role pack check says every sort of finding at once: a pack that doesn't fit no longer hides the others. What applying refuses is unchanged (not tested).
- `access_links`: `reference_fact` / `reference_of` / `live_reference` (the
  presser's reference also answers); `take_back(..., asked=True)`.
- `portal_auth.numbered_by`, `numbers_of`;
  `record_actions.give_if_shown`.

## Whether a ledger account was ever used (unreleased, not tested)

`booking.account_used`, `booking.account_name`, asked of the ledger.

## The comparison with the ledger (unreleased, not tested)

`booking.ledger_balance`, `booking.ledger_account_for`, `LedgerBalance`, `Compared` (D-612).

## Every published list sends the restore mark (unreleased, not tested)

- `resource_api.bind_feed_mark`: `publish_router` without a mark of its own uses
  the bound one, so a hand-made list stops after a restore like the others.
- Each published list's read scope must be a declared right that is not
  sensitive, or the app does not start: no key could carry it (D-665).

## The one currency of a ledger account (unreleased, not tested)

`booking.account_currency`, asked of the ledger.

## Private records on other roads (unreleased, not tested)

`private_records`: one question for other roads, may this viewer know this record;
`query_dataset(known_only=)`; `pointing_at` answers one marker and no count where a
hidden record points; a refused removal then says to ask a super administrator.

## A second sign-in step needs more than the password (unreleased, not tested)

- Staff sign-in through another provider: `staff_sign_in` (switch per connection, links, readiness), sessions say how they began, only staff may install a provider; migration 0076.
- Setting one up also takes a code mailed to the sign-in address
  (`second_factor.mail_code`) or an administrator's code; a portal's own page no
  longer takes the password alone. `portal_second_factor.confirm` always asks it.
- `account_notices`: the owner is told when a step is set up, replaced or taken
  off, and when a sign-in address changes; removed addresses still hear for
  `account_old_address_notice_days`.
- `portal_auth.give_access` refuses to move an existing sign-in to another
  address (`OtherAddress`) unless `move=True`.
- `record_kind.action(confirm_self=True)`.

## The one currency of a ledger account (unreleased, not tested)

`booking.account_currency`, asked of the ledger.

## No comment on a private record is shown outside staff (unreleased, not tested)

## What waits can name its last day (unreleased, not tested)

`shown_to(waits_until=...)`.

## A record class holds no `__x__` value nothing reads (unreleased, not tested)

`Record` and `existing()` refuse one at import, naming class and attribute.

## The one currency of a ledger account (unreleased, not tested)

`booking.account_currency`, asked of the ledger.

## A record's action can ask the presser's own code (unreleased, not tested)

`record_kind.action(confirm_self=True)`.

## A suspension told by another application (unreleased, not tested)

`access_holds.place(..., source_suspension=True)` with no acting person also
holds a Super administrator; the last one is still refused.

## A month that takes no entry (unreleased, not tested)

`booking.MonthRefused`, a `LedgerRefusal`: another day may take the entry.

## Accounts that are never revalued (unreleased, not tested)

`booking.declare_unrevalued_accounts` / `unrevalued_accounts`: a module names
clearing accounts whose foreign figures are no foreign money.

## A published list can name what it no longer sends (unreleased, not tested)

`ResourceDeclaration.left_out`: ids the summary names and the reader leaves out
of its comparison.

## A card's holder sees their own lines (unreleased, not tested)

- A record kind can ask further rights of whoever opens its files (`resource(file_rights=...)`; D-949; not tested).
- A save the database ended for another's sake (deadlock, lock not free) answers 409 "Someone else is changing this. Try again." on every page and API (D-1058, not tested).
- A module may offer a step or a create form only while it applies (`Step(offered=)`, `resource(creates_when=)`) (not tested).
- `declare_role_account` and `account_class` beside the ledger (not tested).
- `choice(offered=)`: a value nothing composed can carry is left off forms and not taken there (not tested).
- `clearing_refusal` and `bank_ledger_account_refs` (the unreleased
  `account_currency` is gone).
- `expenses.card_line` in `OWN_KINDS`; its holder may say what it was for, that it was private, or dispute it.

## Card ledger accounts (unreleased, not tested)

- `booking.card_ledger_accounts` and `declare_card_ledger_accounts`.

## The history of settings is never cleared (unreleased, not tested)

- `ends=removed_only("when")`: a record removed under a condition is no longer said to be kept (not tested).
- **Removed:** `settings_resolver.prune_setting_history`. It deleted the record of who changed a setting, with no
  minimum; nothing in the platform called it.

## A late lock under the root; another module told in the same save (unreleased, not tested)

## A command that follows another module's command (unreleased, not tested)

- `commands.Because`, `Command.consequence` and `ModuleManifest.consequences`: inside a command's `then`, a command its
  module names may run for somebody without its right, where the second command's own module agrees from its locked rows.
  Nothing follows further, and the audit line says which command it followed.

## A company may stop taking what outsiders send (unreleased, not tested)

- `resource(sends_when=)`: asked before a record of another audience is offered or made (`create_own`, the portal).

## One list of channels (unreleased, not tested)

- `dotmac_kernel.channels`: connectors declare channels, the integrator lists connections, the contact module says
  where a person is reached. `OutboundMessage.connection` / `create_dispatch(connection_id=)` pin a chosen connection.

## A late lock under the root; another module told in the same save (unreleased, not tested)

- `command_guard.hold_under_root(db, rows)`: a command with a root locks rows of its own declared tables late.
- `command_guard.told(db, module, writer)`: inside a command, the open money tables of `module` that name `writer`, and
  no others, may be written; from here on a table's `writers` is read.

## One list of channels (unreleased, not tested)

- `dotmac_kernel.channels`: connectors declare channels, the integrator lists connections, the contact module says
  where a person is reached. `OutboundMessage.connection` / `create_dispatch(connection_id=)` pin a chosen connection.

## A coded link's choice (unreleased, not tested)

- `LinkAct` choices, and an act as the record's own person through the ground `access_link.visit`.
- `LinkPurpose.enquiry_address` and `hours`; a code to a phone number goes by SMS.

## Map page type (not tested)

- Prerequisite `road_only.v1`: a module migration that closes a table orders itself after `0052_road_only` through it.
- Test kit: a case for every `follows=` cause (`caused`, `caused_cases`) and for a decision's vote (`vote_case`); a question gets an answer of its own kind (date, number, first choice, record); `press` for recipes; the kit's person is answered their rights by the context, on commands as on the API.
- `testing.kind_conformance`: each step is pressed on page and API with status, audit line and entry checked; from-statuses are walked; `StatusByAction` is red under its own name (`answers`, `stepped_kinds`).
- `day(..., ends=True)`: a record with that day is not offered in any picker.

- An optional reference (`reference(of=)`) may be filtered by its id, so a
  record page can list and open what names it; still never searched or sorted.
- `page_types.MapPage` and `MapLayer`: a declared page of records with a place on the map.

## Retired roles, sign-in limits (unreleased, not tested)

- `Role.retired_at` (migration `0062_role_retired`): a retired role is given by no road.
  The upgrade adds one empty-able column and changes no row. Going back drops it
  and forgets which roles were retired, so they can be given again: note them
  first.
- `signin_limits`: sign-in tries and the wait are company settings with a floor; `account_attempt_wait(..., tries=, seconds=)` only makes the limit stricter.

## A secret part of a message; a round-the-clock calendar (unreleased, not tested)

- `shown_to(fields=)` may name a computed column of the resource.
- One switch per kind of outsider (`portal_open_*`, `portal_switch`): shut, the
  portal answers 404, open sessions too. Customers on, the others off.
- `resource(barred=)`: rows the staff never see, whatever rights they hold.
- `kind(staff_money=)`, `ModuleManifest(holds_staff_money=)`: kinds with staff's
  pay are in no automation (`outward_resources`). `resource(barred_why=)`.
- `open_pages`: every other route a module opens without sign-in is declared,
  counted, bounded and kept uncached; the start refuses one that is not.
- `shown_to(through=named_by("module.kind", account=, record=|column=, while_=,
  as_text=, held_by=, signed_in=))`: an audience sees a record through a row that names it, on every
  road, only while the row holds. A row that can't end, names no account or
  no declared link is refused; where rows name the record the audience only
  sees it.
- `public_page_over_limit`: the limits of a page anybody may open, counted
  across processes; refused when they can't be counted.
- `create_dispatch(..., secret=...)`: the part named `{secret}` is stored sealed and put in when the message is sent, replaced by "link sent" once it is finished (migration `0061_link_sent`). Password and invitation links use it: an app without the app key can't send them.
- `work_calendar.calendar_for(..., "always")` counts every hour of every day.

## Unreleased

- `module_choice.on_switching_on`: what a module sets right in the press that
  switches modules on, as `on_switching_off` for those switched off. Not tested.

- Test kit: a required record box composed into a select gets a made record, as a record box does (not tested).
- Test kit: `samples.kit_sample(rights=)` adds rights for its kind only, and `samples.unsaved()` says when nothing is saved (not tested).
- The start refuses to let out a field whose name looks private, or is a phone or an address, unless its table declares it harmless. (not tested)
- Test kit: a step taken on a cause asks the audit line only of a kind that keeps a history; the status and the refused cause are asked of every kind (D-1280; not tested).
- Test kit: a press with a box the page does not offer, or without one it needs, is refused in words (`samples.NotOffered`; D-1258; not tested).
- ``shown_to(..., account="id", owned_by=column)``: a record shown by its own id
  still says whose it is (not tested).
- One answer to "is this retired", for choice lists and writes: a record retired by a word is not offered (D-853; not tested).
- `booking.Entry` has `may_post_later`. (not tested)
- The books are not switched off or on while a module with its own list of kept orders runs (until K1 to K3; not tested).
- A key for a connection between apps (`CONNECTION_KEY_APPLICATION`) does not end with its maker and opens no route as a person. (not tested)
- A person may change the amount of their own draft cash advance on their own page (`OWN_ACTIONS`; decided 2026-12-27; not tested).

- ``shown_to(..., account="id", owned_by=column)``: a record shown by its own id
  still says whose it is (not tested).
- An insert or update of many rows run through the session refuses a retired record a person handed in, as a single row does (not tested).
- A step that stops, withdraws or takes back asks the person who presses it why (page, API, import), unless its `no_reason=` says why not; code, jobs and rules that press give none (not tested).
- One answer to "is this retired", for choice lists and writes: a record retired by a word is not offered (D-853; not tested).
- `choice(offered_for=)`: a value offered by the company's say (not tested).
- `booking.Entry` has `may_post_later`. (not tested)
- The books are not switched off or on while a module with its own list of kept orders runs (until K1 to K3; not tested).
- A taking back with its own entry follows what it takes back into this app's books (K1; not tested).
- A key for a connection between apps (`CONNECTION_KEY_APPLICATION`) does not end with its maker and opens no route as a person. (not tested)
- A key for a connection between apps (`CONNECTION_KEY_APPLICATION`) does not end with its maker and opens no route as a person. (not tested)
- `booking.Entry` has `may_post_later`. (not tested)
- A taking back with its own entry follows what it takes back into this app's books (K1; not tested).
- A taking back with its own entry follows what it takes back into this app's books (K1; not tested).
- The books are not switched off or on while a module with its own list of kept orders runs (until K1 to K3; not tested).
- A record named after the one it reads under gets a data code of its own (`accounting.budget_approval` was a second `accounting.budget`, and the app did not start).
- A published resource may say which rows a caller is told of (`rows_for`). (not tested)
- "Switch on" and "Switch off" now ask the record's check and needs, as a change
  of the form does. `resource()` takes `check=` (the module's own refusal, on
  every road) and `always_off=`.
- A declared action's `sets` asks the record's check, except where the action
  is `even_off`, a reversal or ends the record. `assets.vehicle`
  `change_registration` now says a taken plate at the field.

- A kept taking back says where what it takes back stands (`KeptOrder.here`); such a one goes in no daily total (not tested).
- A document the books booked and taken back while they are away is kept, and reversed once they are back (not tested).
- Needs: `kind(must=(must(...),))` and `dotmac_kernel.needs.missing` say what is
  needed beyond the database, on making, changing and every wired step; an
  action's `optional=` now covers `sets=`, so a field it writes is needed unless
  named. `Incomplete`, `lists.SaidRefusal`, `dotmac_kernel.conditions` (moved
  from workflow-runtime) (not tested).
- A step code presses with something missing raises `Incomplete`;
  `action(even_off=True)` goes on and says so in its history (not tested).
- `dotmac_kernel.still_missing`: one list of what records lack; migration
  `0068_missing_notes` keeps the step a job could not take (not tested).
- `shown_to(..., seen=, seen_in=)`: the portal keeps when that audience first
  opened a record; `sealed=` names actions refused if the record or its lines
  no longer say what was shown (not tested).
- `Kind(unrecorded=)`: fields the history names as changed and never holds.
- `allow_own_location(request)`: one page may ask the browser for the location;
  every other response still blocks it (not tested).
- `doctype_resource.kept_references`: the optional records a list's rows keep
  the names of, so a page can link them (not tested).
- A button on every record is for the modules named in `EVERY_RECORD_MODULES`;
  buttons stand in the relationship register as `button` (not tested).
- Data knows which of its fields are free text (not tested).
- `action(warns=)`: what confirming does (not tested).

- `doctype_resource.kept_references`: the optional records a list's rows keep
  the names of, so a page can link them (not tested).
- `ModuleManifest.record_buttons`: a module's button on another module's record
  page, under that action's own right (not tested).
- `record_numbers.series_rule` and `give_one`: one number of a declared series,
  in the asker's own save (not tested).
- `shown_to(creates=, named=)`: another audience sends a new record; the owner
  comes from the sign-in, so many per hour (not tested).
- `work_calendar`: the company's calendars (working days and hours, one
  default) and dated days off; migration `0060_company_calendar`.
- `Kind(unrecorded=)`: fields the history names as changed and never holds.
- `allow_own_location(request)`: one page may ask the browser for the location;
  every other response still blocks it (not tested).

- A hidden value may be given by another audience (`shown_to(secrets=)`, `give_secret`): Set or Not set and a new value, never the old one (not tested).
- A contribution may go to a `works_with` module; `Check` and `Partner` are the entries for two modules that may not import each other (not tested).
- A hidden value may be given by another audience (`shown_to(secrets=)`, `give_secret`): Set or Not set and a new value, never the old one (not tested).
- A contribution may go to a `works_with` module; `Check` and `Partner` are the entries for two modules that may not import each other (not tested).
- `work_calendar`: the company's calendars (working days and hours, one
  default) and dated days off; migration `0060_company_calendar`.
- `display.currency`: the company's currency, beside its time zone
  (`company_currency`).

- `read_data` reads another module's data as the person may; `listed_currencies`;
  an action with `when=` is shown and run only while it is on.

- `existing()` keeps a number's rule; a link to another module's record names its
  data; `resource(more=...)` adds record actions; `record_files` is where a portal
  asks for files.
- A hidden value may be given by another audience (`shown_to(secrets=)`, `give_secret`): Set or Not set and a new value, never the old one (not tested).
- A contribution may go to a `works_with` module; `Check` and `Partner` are the entries for two modules that may not import each other (not tested).
- `Kind(unrecorded=)`: fields the history names as changed and never holds.
- `allow_own_location(request)`: one page may ask the browser for the location;
  every other response still blocks it (not tested).

- `position` and `path` fields; a kind with one answers `map.json` behind its read right; places have a map point (not tested).
- `regions.Region` (`0064_regions`, prerequisite `regions.v1`): our own parts of the working area; rights `region.read` and `region:write` (not tested).
- `places_web.places_modules()`: list and form of Place and Region from their definitions, administrators to start, and `Join into another region` with a preview of what moves; `module_manifest` owns no table of a kernel kind (not tested).
- `Kind(unrecorded=)`: fields the history names as changed and never holds.
- `allow_own_location(request)`: one page may ask the browser for the location;
  every other response still blocks it (not tested).
- A hidden value may be given by another audience (`shown_to(secrets=)`, `give_secret`): Set or Not set and a new value, never the old one (not tested).
- A contribution may go to a `works_with` module; `Check` and `Partner` are the entries for two modules that may not import each other (not tested).
- `Kind(unrecorded=)`: fields the history names as changed and never holds.
- `allow_own_location(request)`: one page may ask the browser for the location;
  every other response still blocks it (not tested).
- `position` and `path` fields; a kind with one answers `map.json` behind its read right; places have a map point (not tested).

## Sealed signing keys (unreleased, not tested)

- `signing_key`: a signer-only key and the approver check.

## Module choice (unreleased, not tested)

- `stays_on` on a manifest, `module_choice.compose` and the choice on
  the platform Modules page.

## First restore mark (unreleased, not tested)

- `dotmac-app-key create` writes `web/restore.mark` when there is none.

## Addresses for a published resource (unreleased, not tested)

- `booking.OrderKeeper`: the ledger of an application without accounting keeps
  what is to be booked (table `booking_orders`, step 0059).
  `kept_not_sent`/`mark_sent` read and mark every kept list; `keeps_own` is for
  a module with its own.
- `resource_api.publish_router` serves a declaration's changes and summary with
  the headers a reader needs, and only the fields offered to the caller
  (`open_fields`: marked for the API, not private, no right of their own). The
  header names and `feed_path` live here now. It also serves a health address
  and the publisher's restore mark.

## Error reports through the connections page (unreleased, not tested)

- `MONITORING_ERRORS_DSN` is gone. The address and key are a connection; the
  integrator writes them to `errors_address_file`, read at start, and an
  installed sender (entry point `dotmac_kernel.error_senders`) sends. A bad
  value no longer stops a start.

## One-time links and codes in messages (unreleased, not tested)

- `create_dispatch(..., secret_until=...)`: the text is erased once the message is
  sent or given up, and nothing is sent after that moment
  (`delivery_dispatch.expire_secrets`, migration `0058_message_secret`).

## Callback addresses in error reports (unreleased, not tested)

- What follows a prefix given to `hide_path_below` is hidden in error reports and
  scrubbed text too, not only in request and access log lines.

## Erasing old message text (unreleased, not tested)

- `delivery_dispatch.redact_dispatches` empties the address and text of finished
  messages older than a given time.

## Health figures (unreleased, not tested)

- `HealthSection.page` and `.alarm`; with metrics on, `app_health_lines{section,state,alarm}`
  and the time of reading, counts only.

## 0.1.0a115 — unreleased

- Banking has lock rank 600.
- Settings: `settings_resolver.write_owned` writes a setting that names an owning
  command (`SettingSpec.owned_by`). It refuses another command, an unregistered
  setting and a missing person or reason.
- Resource API: the change list is fenced by unfinished saves of any login.
  `stamping_trigger_ddl` now marks each save, migration `0053_settle_save_mark`
  adds `public.dotmac_oldest_unfinished_save()` (EXECUTE for `app_user` and
  `platform_api`), and `settle_bound` uses it; the `pg_stat_activity` view is no
  longer read. A complete list now has `ChangesPage.fence`
  `complete` (was `pg_stat_activity`). On a standby the resource is refused. Upgrading: replace
  each published table's trigger (`drop_stamping_trigger_ddl` then
  `stamping_trigger_ddl`, one transaction) or its resource is refused.
- Command road: a command may name one `root`, locked first, after which its
  rule reads through `Locked.session` (`commands.root_problems` for a module's
  test); `more_bookings` books further documents in the same save
  (`Booking.of`); a booking `Line` may name a `role` instead of an account.
  Lock ranks for subscriptions, payments, billing, collections, money flows and
  accounting.
- `audit_record.acting`: the module that owns a kind with steps moves its status
  in its own service, inside a money command and by a declared action.
- `booking.Entry.rate`, and `Ledger.not_booked`: a refused booking that may wait
  is reported to the ledger.
- Money guard: only `commands` starts a command; a failed save leaves nothing
  counted as checked; `command_guard.starting_states` refuses a new record in a
  later state; an insert that updates on conflict is a change;
  `stray_functions` lists database functions the app may run and no module named.
- A list action locks its record `FOR NO KEY UPDATE`.
- Command road repairs: `run_together` saves all or none; a held record answers
  `busy` and a repeatable run is tried again; a record made in a save can be
  moved in it; `money.exact_amount` takes an amount as it is or refuses.
- A command books in its own save through `dotmac_kernel.booking`: the
  application binds a `Ledger`; a booking must happen or may wait; the answer
  says `in_books` apart from the state. A command may be for a person only, need
  a reason, and say why it cannot be done (`commands.why_not`). The audit line
  keeps the request key, the reason and the booking's reference.
- `middleware.observability.hide_path_below(prefix)`: what follows a prefix
  that holds a key is not logged, in the request line or a server access log.
- A kind with steps and no money works from its definition alone: names, rights,
  history words and lock order come from it. `doctype.children_of` names what is
  part of a record.
- A command locks a record's lines, links with details and this module's added
  fields with the record, and looks them up again after the locks.
- `record_actions`: the actions of a record kind become commands on the road,
  with one reversal rule for every kind that posts, and `offers` says why an
  action cannot be done now. A kind with steps changes its status by these only,
  on every road; a command may also write such a record's table when it holds no
  money.
- `purge_list_keys` is public, for an app that runs no relay.
- Forms keep what was typed after a refusal, an error or a repeat send
  (`AlreadySent`); after a colleague's change only touched boxes are kept. A form
  field reads type, heading and choices from its column (`field(type=None)`). A
  NUL character is refused at its box.
- Record kinds pick linked records (`record=`) with the person's rights, search them
  on the choices road, and keep what a person may not see. Money is held to its
  currency's decimals. `ActionSpec.held`, `list_of(picks=)`.
- Record kinds: `action()` for other actions, in the one command shape; every
  question is passed and checked; what a command returns is checked; `start=`
  refuses a secret or wrong-type setting; an enum is chosen by value.
- Change forms pass the command only what the person changed (`ActionSpec.untouched`,
  "Nothing changed"), with typed values and a typed record id.
- An action with a kind shows only the refusal words it declared; any other is a
  referenced failure. A command must list its words in `refusals=`.
- A record kind's create form, offered by right, opening with column defaults and the
  settings named in `form(start=)`. `ActionSpec.start` (list actions). `record_kind`'s
  list heading is `heading=` (the data's `title` names a record).
- A record kind's change form: offered fields per person and record, typed values to
  one command, the version check with the colleague's change. `ActionSpec.offered`;
  `asked_fields` and `clean_action_values` take the record id.
- `record_kind`: a marked data object, a name, an address and its create and change
  commands, unfolded into the list declarations. What could not work does not start.
- A declared list passes the asker's audience to its data; only staff pages and the test kit name one.
- The relay removes expired repeat-protection rows of list actions; bulk rows now end too.
- The derived version uses the one organisation condition, so `THIS_ORGANISATION` works.
- Audit lines written while a list action runs carry its audience.
- The general 500 page shows the reference number that is in the log.
- A `hard` action runs only on the counts its preview showed (`counted_seal`,
  `CountsChanged`). `ActionSpec.refusals` declares a command's words;
  `DomainError` takes a `refusal` code.
- Kinds of list action (`ActionSpec.how`): look, show a secret (refused for
  now), help, change and hard, each with fixed confirm, reason, recording, limit
  and version rules. A kinded action shows a person only declared words or a
  reference number, and writes the audit line `list.action`.
- An action's `permission` may name several rights; all of them are needed.
- `derived_version`: a keyed version of the fields a person may change and the
  state fields, tied to organisation, kind, record and person; never a secret.
- The repeat protection of an action is keyed and expires
  (`lists/request_key_hours`). A command that commits or rolls back is refused,
  for every action. Screens draw no reason that is not a declared word.
- `exceptions.ReferencedError`: a 500 that carries its reference number.
- `list_export.ExportJob`: a scheduled job as the one who exports, checked
  against what the runner claimed (`audit_record.claimed_run` /
  `claimed_job`), never against a name a handler sets with `job_actor`; refused
  in a web request or on a session with a person.
- `dotmac_kernel.runner_rights`: the rights of a limited login as one written
  list; a helper writes the grants and row fences in the app's migration, and a
  check compares the list with PostgreSQL's catalogue as that login.
- `0049_public_schema_create` takes CREATE on schema public from everyone.
- `export_dataset`: related fields (`<link>.<field>`, only with read and export
  right of the related data) and further `parts` in one file (a sheet each, or
  CSV blocks). `Dataset(lines_of=LinesOf(...))` with `DatasetQuery.owners`
  exports records together with exactly their lines.
- `export_dataset`: a layout's lines above the table may stand
  `{organisation}`, `{month}`, `{month_short}`, `{month_year}` or `{period}`;
  never over a field carried exactly, and a period it cannot name refuses.
- `field_values`: one value read by its type (`read_value`, `Formats`,
  `ValueRefused`), strictly and without guessing, for forms and files alike.
  A number with thousands separators never begins with 0.
- `money` lists the whole of ISO 4217 (published 2026-09-17). `currency()` now
  answers 0, 3 or 4 decimals where it answered 2 (for example XOF, KWD, CLF).
- A data object's column may say it is the record's state (`state`) and which
  values a new record may start with (`starts`).
- `money.registered_currency`: input can be checked without a guess.
- `dotmac_kernel.list_of`: a list declared once from its data, with columns,
  filters and tabs asked for per request, and its file through
  `ProductAssemblySpec.list_export_road` (default `kernel_export_road`).
- A declared list refuses a private field as sort, order, filter, search or
  tab, at start and at each request. `query_dataset` itself is unchanged.
- `dataset_query.related` with `through`: filter by a reference one or two
  declared relationships away (`EXISTS`, the organisation on every step, every
  right on the way), by a set of at most 500 ids or `none`.
  `FilterSpec.many` takes several offered values.
- `dataset_query.counted`: how many related records each record has, by the
  related data's own right.
- `dotmac_kernel.testing.list_conformance`: the checks every declared list
  passes.
- `migrations.start_check`: an image's entry point runs `run` in front of its
  command. A web, worker or scheduler process (`dotmac_durable_timers.run`
  included) starts only on a database at exactly the image's revisions;
  `EXIT_WRONG_REVISIONS` says that this was the reason.
- Audit lines written by hand hide a named value at any depth, also when the
  whole line is one field entry. More names are sensitive: network and
  second-factor credentials, `nuban`, bank account, pay and position names. A
  yes, no, nothing or empty text stays as it is, and `credential_id` and
  `credential_version` are stored: they only say which credential.
- `upgrade_check`: what a caller prints (`report`, `describe_error`) carries
  rules, counts, error types and constraint names; records and full error text
  go to a private file (`listing`, `full_error`, `write_private`).
  `claim_upgrade` takes the upgrade lock, refuses while another login is
  connected and sets the transaction's time limits.
- `dotmac_kernel.migrations.upgrade_check`: an application lists the questions
  (one query per thing a new revision refuses on); `check` asks them read-only,
  each with a time limit, and returns every finding at once. `coverage_gaps`
  names the new revisions that could refuse and are neither asked about nor
  explained. `autocommit_revisions` and `lock_room` answer whether an upgrade
  can be one transaction.
- `read_list` and `all_records` refuse a viewer without the data's permission,
  before anything is read. A list leaves out the fields the viewer may not see
  (`ListReading.columns` names the others). `all_records` takes the list's
  filters and answers yes only when every id is a record the viewer reads. A
  private field's value is not carried in a page cursor, only a keyed
  fingerprint of it: a changed value starts the list again. A record's key
  stands in cursors and links, so it must be meaningless. A `one_of` condition
  that reads an undeclared column is refused at start. A refused filter value
  is not written into the audit line.
- The export gate opens its own savepoints with
  `dotmac_kernel.transactions.conflict_savepoint`, so it runs inside a host's
  command boundary that admits only that release. A limit that cannot be read
  now logs the failure's class and code.
  `display.load_display` opens the same savepoint for an installed display
  source, so a data-object export works there too.
- Command road. Kernel migration `0052_road_only` adds `public.dotmac_road_only()`;
  `command_guard.road_table_statements` closes a table to all but its commands
  and migrations. `commands.run_together` runs several commands in one save
  (locks first, one order); a second `run_command` that needs new locks raises
  `LockOrderError`. A platform table is refused as a road table, a module with
  commands needs a lock rank at start, and 4 and 4.00 are one request.
- The road limits how long a command waits for a lock, runs a statement and
  sits idle holding records (settings `command_road.lock_wait_seconds` 5,
  `statement_seconds` 30, `idle_seconds` 60).
- Job rights come from a runner only: `audit_record.job_run`. `job_actor` names
  what is recorded and gives no right. A job and a task with one name and
  different rights are refused.
- Database error texts keep no row values. New `dotmac_kernel.database_errors`:
  `install_database_error_cleaning()` (one listener on SQLAlchemy's `Engine`
  class) and `clean_database_error()` for a driver used directly. The log
  set-ups (`install_logging`, `install_redaction`) call it, so a process that
  has one of them has it. The text is the server's primary message and the
  PL/pgSQL function and line: DETAIL and HINT are gone, bound values are hidden,
  and quoted text stays only where it names a part of the schema. Code that
  read values or quoted text from an error's message must read `diag`.
- `scrub_text` cuts a database DETAIL to the end of the text, not of its line.
- A locked read gives the row as it is now. New `dotmac_kernel.locked_reads`:
  `install_fresh_locked_reads()` (one listener on `Session`), installed where
  the database error cleaning is. With unsaved changes to a class the read
  loads, and autoflush off, the read behaves as before and logs the class and
  the place; `refuse_unsaved_locked_reads()` raises instead, for tests. Locks on
  columns only, Core and text statements are unchanged. New app check finding
  `start-up:locked-reads-not-fresh`.
- `display.install_display_source`: an app that keeps its settings elsewhere
  says where the time zone and date formats come from (data exports, approvals
  and durable timers then ask it).
- Breaking: `SourceFilter.reads` has no default; a hand-written filter states the
  other declared fields it reads, `()` for none.
- List cursors are refused when `SESSION_HASH_SECRET` is unset, empty or blank,
  and production start-up refuses an empty or blank one as it does the default.
- `query_dataset` takes only SQL functions listed as giving one value per row
  (`dataset_query.allow_row_function` adds one; never a name that gives several
  rows, an aggregate or a window function), and refuses columns of no declared
  table and whole rows.
- A computed field of a `query_dataset` reads only declared columns. It reads a
  protected one only when it declares the same permission itself, and private if
  the column is; a field marked over open columns is refused.
- A join may not read a permission-bound column; it may read a private one, and
  what it compares with that column is private too.
  `dataset_query.protect` declares a column the list does not offer. Refused too:
  a protected column in a join condition; `count`, `sum`, `min`, `max` and any
  subquery in a field; `prefix_with`, `suffix_with` and hints.
- Every list read and export of a `query_dataset` refuses without
  `SESSION_HASH_SECRET`, naming it (`ReaderNotConfigured`).
### For the apps

- A period counts days of the `display`/`timezone` setting, and UTC where an app
  registers no such setting. ERP and Sub must register it with their own zone
  (code that builds a `DatasetQuery` itself passes `zone`), and each tests that
  its zone reaches the reader.

### Changes
- Exports: a key field may use `0.00;[Red]0.00` (a negative amount is refused)
  and `dd/mm/yyyy;@`.
- Exports: `0.00;[Red]0.00` takes no negative amount in any column. A workbook's
  heading lines wrap and widen no column past 30 or past a chosen width; a
  chosen width gives way only to a file kind's data.
- Exports: `ExportResult.content_sha256` is the digest of a CSV, or of a
  workbook's sheet; `export_dataset` takes `expected_content_sha256` and refuses
  other content with the same count and totals. An Excel format that rounds a
  key amount is refused also where the layout computes the column.
- A file kind's workbook column widens to its longest value.
- Exports: `LayoutColumn.type` says what a rule gives, and
  `dataset_export.preview_layout` writes a layout from the fields' examples.
  `ExportResult.totals` sums each amount by currency, `export_dataset` takes
  `expected` (the count and totals shown) and refuses if they differ, and
  `LayoutColumn.kept_by_excel` writes digits as `="..."`.
- `dataset_query.query_dataset`: a `Dataset` with its reader from one declared
  query (rights choice, outer joins on unique keys, forward cursor). A
  `SourceFilter` may list its only `values` and states what it `reads`; a
  filter's value is audited only if nothing it reads is private.
  `DatasetQuery.moment` fixes "now" for a question. No migration.
- The default export limit (`lists/export_row_limit`) is 100,000 rows.
- The command road (`commands`): one command on locked records, its right and
  person taken from the session, the same answer twice. A saving hook
  (`command_guard`) for money tables; manifests state `lock_order`,
  `money_tables` and `commands`. Jobs and tasks may declare `permissions`.
  `ConflictError` carries a `code` into the 409 answer.

## 0.1.0a114 — unreleased

`dotmac-reporting` is not in this package set: neither app uses it yet. Its
data-object changes and `rp_0008_export_note` come in the next set, with file
layouts (1b), when ERP's export job needs them.

- A period counts days of the app's zone (`DatasetQuery.zone`), each end on its
  own, and a reversed period is refused.
- A workbook text that looks like an Excel escape reads back as written.
- Exports: `list_export.export_rendered_file` puts a PDF the app renders through
  the gate: the export right, the caller's full row count against `max_rows` and
  the export limit before anything is rendered (`ExportPdfTooLarge`, which names
  the CSV only when there is one that would take the rows), and an audit line
  with `format` `pdf`. The renderer returns the rows it printed; another number
  than the one counted is `ExportChanged`. A renderer that raises leaves an entry
  `failed` in the caller's transaction, which the caller commits to keep.
- Exports: `export_list` refuses with `ExportChanged` when the list gives fewer
  or more rows than it counted, instead of writing what came.
- `TaskSpec.on_failed` (another task of the module, taking `jobs.RunFailed`, queued
  when a run ends for good without success) and `TaskSpec.cancel` (`"run"` or
  `"owner"`). A wrong `on_failed` is refused when the module is declared: the
  target must retry any failure (`retry_on=(Exception,)`) and declare
  `cancel="owner"`, so that a signal is not lost by one error or a click.
- Migrations: `moved_dependencies` compares what each revision waits for with an
  assembly's checked-in record. A binding that moves under a revision databases
  already hold makes Alembic skip the provider's newer revisions; the reference
  assembly now refuses that, and proves each bound revision supplies its effect.
- Settings: kernel migration `0048_secret_setting_rows` adds a restrictive row
  policy: a role without table-level `UPDATE` on `public.domain_settings` sees
  no row with `is_secret`. `tenant_settings.v1` accepts the published policies
  with or without it; `tenant_settings_secret_rows.v1` (bind to `0048`) says it
  is there. The migration and the check must be installed together: an older
  check refuses the new policy.
- Settings: overwriting a setting writes its spec's secret mark onto the row.
- Monitoring: `monitoring.scrub.install_redaction()` for an app that keeps its
  own log set-up, called first in web, worker, beat and scripts: every record
  and uncaught error loses outside addresses' paths, keys, tokens, e-mail
  addresses, account numbers and phone numbers, and `httpx`, `httpcore`, `requests` and
  `urllib3` write warnings only. `scrub_event` does the same for an error
  reporter and drops queries and fragments. The redactor's list of sensitive
  names, which both use, gains `auth` (whole name or last word), `iban`, `nuban`,
  account-number words and access-key spellings. A database error's statement is
  kept, without what is quoted in it, and long hex values are read only when
  named as a fingerprint. No migration.
- Exports: data objects. `Dataset` gains an export right, a fixed order and label ids, `SourceColumn` a label id and an example,
  `ColumnType` `DATE`. New `dotmac_kernel.dataset_export.export_dataset` with
  `ExportLayout`: both rights and the right of every field, one snapshot, exact
  fields once and alone, CSV and Excel read back, and layout, version and file
  hash on the audit line. A column catalogue may name its data object
  (`dataset`); a column that differs from it stops the start.
  `SourceColumn.private`: a personal or sensitive field, never chosen by
  default, in `export_dataset` and reporting's export. A column named for a
  secret is refused.
- Data-object exports: Excel's limits hold for Excel only (a list writes what Excel
  cannot hold as text, a file kind refuses); an exact field takes only a format that
  shows it whole and a plain-digit amount; a filter's value is audited only when it
  is a field that is not private or `SourceFilter.recorded` says so.
- Lists: **breaking**: `ExportAudit` takes `actor_id` (the signed-in account)
  in place of `actor`. The export audit line records the account only; it no
  longer records the account's id as the person's.
- A database restored with `pg_dump` and `pg_restore` passes the setting history
  check of `tenant_settings.v1` and the party type check of the identity
  provisioning catalogue. PostgreSQL prints those rules differently after a
  restore; both printed forms are accepted and no other rule.
- Exports: rows and cells of a fixed workbook carry their address (`r`).

## 0.1.0a113 — unreleased

- Tests: `dotmac_kernel.testing.file_answers.FileAnswers` shows that every file
  a running app answers with came through the export gate.
- Exports: rows and cells of a fixed workbook carry their address (`r`).
- Exports: `original_cell` still takes the apostrophe off a spaced phone number
  marked by an earlier file or another writer.
- Exports: in a fixed workbook an empty cell keeps the number format its column
  states.
- Exports: `export_fixed_file(line_breaks=...)` names the columns, by number,
  whose cells may hold a line break. Elsewhere it stays refused.
- Exports: `export_fixed_workbook(column_widths=...)`: `"auto"` as before, `None`
  writes no column width, or one width per column.
- Exports: any failure while an app's rows are read or written is a refusal with
  its audit line. The person sees the writers' or the gate's own words, else a
  fixed sentence; the log holds the error's type only, never a value.
- Exports: a fixed bank or authority layout refuses a line with too few columns
  (give an empty cell as `None`), unless it is declared `list_export.ShortLine`
  (a title, a blank line).
- Exports: a phone number such as `+234 801 234 5678` (a plus sign, then only
  digits and single spaces, ending in a digit) is no longer marked as a formula.
- Exports: a row without a declared column now refuses the file (CSV and Excel),
  naming the column; before, the column was written blank. A key present with
  `None` is still blank. A status column may come from its own key or its code.
  `write_csv` raises `ExportRefused` for a missing key.
- Exports: `list_export.original_cell` is the reverse of `safe_cell`: a cell of a
  list export comes back exactly. Not for fixed layouts, which carry no mark.
- Exports: an app hands the gate its row limit with
  `list_export.install_export_limit` (default: the Kernel setting); no usable
  limit refuses the export, and reading it cannot spoil the transaction. `export_fixed_workbook` writes a bank's or an
  authority's Excel layout. `tabular.template_bytes` writes an empty import
  template (headings and at most one example), which needs no gate.
- Exports (third review): the export functions of `list_export` no longer take an
  `audit` argument; the gate writes the Kernel action `list.export` itself
  (`record_export`, for a route that refuses earlier). A fixed file refuses
  non-finite amounts and line-break or byte-order characters, naming the row and
  column. List cells lose control characters, and a formula sign behind unseen
  characters or written full-width is neutralised. In Excel each cell is what its
  value is: text stays text, whatever the column's type. A number of 12 digits
  or more with no format of its own is shown in full. `export_fixed_file` takes
  `kinds`, one per column, and refuses "NaN" and infinity written as text in a
  number or amount column; a kind that is not a `ColumnType` is refused before a
  row is read. Every Excel column is sized to its longest value or heading (at
  most 60), unless the sheet states a width.
- Jobs of the platform: `claim_platform_batch_by_type`, the prerequisite
  `platform_outbox_typed_claim.v1` with migration `0045_platform_typed_claim`
  (EXECUTE for `platform_outbox_dispatcher` only), `platform_worker.run_once_by_type`, and a terminal delivery is dead at once. `JobSpec.mode`.
- What `0045` lets `platform_outbox_dispatcher` do: lease pending platform outbox
  rows of the event types it names, a subset of what it could already lease.
  `claim_outbox_batch` and `claim_platform_outbox_batch` no longer return
  families listed in `claimed_event_prefixes` (written by migrations through
  `migrations.claimed_families`; prerequisite `outbox_kept_families.v1`).
- Upgrading to `0045`: stop an app's own outbox relay before migrating.
- `WebSurfaceContribution.fragments`: the GET routes that answer with a part of a
  page and so declare no `WebPage`.
- An error page is drawn in one of four worker threads kept for it, so a menu that
  waits for the database holds up no other visitor.
- A page's script (`HX-Request`) without a sign-in gets 401 with the code
  `signed_out`, not the redirect that htmx would follow into the open page; so
  does a form it sends after the person signed out.
- `wording.audit_words`: a module names its audit actions, record types and
  fields in its manifest's `words`; the change history shows those names.
  `testing.audit_words.unnamed_audit_actions` lists the declared actions without
  one, for an app's own test of the modules it mounts.
- Error pages draw one shared part, `errors/_refusal.html`; an app with a menu
  puts its own `errors/_layout.html` in front.
- `migrations.verify.DECLARED_REMOVAL_FUNCTIONS` publishes the one function that
  deletes from tables named at run time, with the lists it reads;
  `verify_record_removal` now refuses a body that is not the published one.
- A settings page may place a setting that exists because of the module's own
  contribution to another module's extension point.
- `record_removal_tables` and `record_removal_guards` are declared as
  platform-wide catalogue tables (`models_platform`).
- `ProductAssemblySpec.platform_web_modules` (default empty): the modules whose
  pages may enter `/platform`, the page counterpart of `platform_api_modules`.
  Each such route needs the operator sign-in, a changing route the form-token
  check, and a fixed first segment neither the kernel nor another module uses.
  A listed module that is not composed stops the start. `attach_modules` refuses
  a prefix under `/platform`.
- `SignedInPerson.display`: the time zone and date formats the app shows this
  person; Starter's pages in that app use them. `display.zone_named` reads a zone
  by name, or UTC.
- `fonts.css` names its files relative to itself, so they load in an attached part.

- Readiness compares the migration heads of `ProductAssemblySpec.migration_config`
  with `alembic_version`: a missing head is 503 `database is behind` with the
  module names; a database ahead is not an error. The shared migration
  environment grants the runtime logins SELECT on `alembic_version`.
- Health page: at most `health_max_connections` (2) app connections; wrong data
  from a section, or a time more than `health_clock_tolerance_seconds` ahead, is
  "not known"; the backup limit comes from the checker's status file
  (`backup_status_max_age_seconds` is gone).
- `config.Settings.files_storage_dir` (`FILES_STORAGE_DIR`, default `var/files`).
- `testing.surface_conformance`: a module that declares lists or records is
  checked with stand-in page handlers, so it boots without the staff workspace.
- `dotmac_kernel.tabular`: the CSV and Excel writer, moved from
  `dotmac-reporting` (which now uses it). Separator, byte-order mark, several
  tables in one CSV (`csv_sections`); `csv_chunks` and `xlsx_chunks` need
  `row_limit`, and a CSV stream that stops early ends with an incomplete mark.
- `list_export.export_list`: `file_format` (`csv`, `xlsx`), `delimiter`, `bom`;
  a refusal is audited too; `filename`. Prepared files go through the same
  gate: `export_workbook`, `export_csv_sections`, and `export_fixed_file` for
  layouts an outside party fixed.
- `list_export.safe_cell`: a lone `-` and text that is only a plain signed number
  are no longer marked (`is_plain_number` says which); formula text behind spaces, apostrophes or a byte-order
  mark is marked; a string enum is written as its value.

### Recorded changes

`dotmac_kernel.audit_columns.audited` declares a table's private and harmless
columns; `dotmac_kernel.audit_record` writes one audit line per row created,
changed or deleted through the ORM, in the same transaction, and refuses every
other write of a recorded table. The sign-in guards name the actor
(`set_audit_actor`); a running job is the actor where no person is
(`job_actor`, `install_celery_job_actor`). Four Kernel audit actions:
`record.created`, `record.changed`, `record.deleted`, `record.migrated`.

- ORM `update()`/`delete()` statements are recorded row by row, up to the new
  setting `audit/bulk_row_limit` (5,000); `as_one_line` records one line.
- `dotmac_kernel.migrations.environment.run_online_migrations`: an app's
  `env.py` runs migrations through it, so that they may write recorded tables
  (one line each, `recording_migrations`); the app check asks for it.
- Start-up refuses a recorded table that a database cascade could change unseen.
- A private primary key or a differing second declaration is refused; custom
  column types are private, encrypting ones always.

- `dotmac_kernel.map_settings`: the `map.*` settings (background, start
  position, layers, colours, refresh and day playback) and the platform
  setting `map.file_directory` (`MAP_FILE_DIRECTORY`).
- `dotmac_kernel.map_files`: every tenant web facet serves `maps/<name>.pmtiles`
  from that folder, behind the facet's own sign-in.
- Floor of `dotmac-integration` and
  `dotmac-staff-workspace`: `dotmac_kernel.app_health`, `.monitoring`,
  `.logging.setup_logging` as now installed, `ModuleManifest.health_sections`,
  `public_probes` and `readiness_checks`.
- Extra `tracing` needs OpenTelemetry 1.28.0 / instrumentation 0.49b0 or later:
  earlier ones import `pkg_resources` from setuptools.
- Health page: working, not working or not known (never working by default);
  each part has its own time limit; backups are read from the checker's status
  file; installation parts follow the declared `TENANCY` (nobody sees them
  where it is not declared); the audit line of a mark keeps what was marked.
- Monitoring never changes what it measures: every metric call is caught,
  counted (`monitoring_metric_errors_total`) and forgotten; pool numbers are
  read when asked for, not at checkout.
- A relay inside a job records its passes and, at the end of each run, the age
  of the oldest waiting event, zero included. Parked events are still written by
  `relay_process.report_backlog`. Every job's run counts start at zero.
- `dotmac_kernel.monitoring` (first part): `setup_monitoring`,
  `MonitoringSettings`, one redactor and a JSON formatter with a field
  allow-list. Nothing changes until an assembly calls `setup_monitoring`, except:
  an inbound `x-request-id` must now be a short plain id (`valid_request_id`),
  and the request log record carries the route template as `route`.
- **Behaviour change:** `setup_logging` (and so `create_app`) now installs the
  same closed-by-default set-up. Text arguments are not filled in, a message
  built with an f-string or held in a variable is not shown. The standard
  console and file handlers are ignored; any other handler is refused
  (`LogHandlerRefused`) unless wrapped in `closed_handler`, which hands it the
  finished line only. Call the set-up first in each entry point (worker
  processes included): earlier output is not checked. The settings are read
  once; a change needs a restart.
- Monitoring M2: request metrics by route template, a protected `/metrics`
  (extra `dotmac-kernel[metrics]`, off by default), `/health/live` and
  `/health/ready` with named checks (off until
  `MONITORING_HEALTH_ENABLED`; refused at the start if the app has those paths), and
  `app_build_info`.
- Health is on by default. `/health/live` and `/health/ready` say only ok or
  failed; ready includes the columns sign-in reads (`ModuleManifest.
  readiness_checks`; the login module declares its own). Modules declare
  public probes (`public_probes`) with a reason. An app with its own route at
  one of those paths is refused at the start.
- The scrape token is `METRICS_TOKEN`. Without it `/metrics` answers only a
  loopback connection to a loopback host name with no proxy header.
- Log lines are queued and never block the app; drops are counted. A date in a
  message argument is hidden; a declared field may show one.
- An id field holds only a UUID or `<declared record type>:<id>`
  (`MONITORING_LOG_RECORD_TYPES`); a bare number is hidden.
- Log lines never carry a network address: `client_address` becomes
  `network_code`, a short code keyed from the session hash secret. `account_id`
  and `person_id` are fields. The platform console has a read-only Monitoring
  screen.
- Monitoring M3: a Celery job's lines carry its task and the correlation id of
  whoever queued it; runs and durations are counted by task and status. A
  worker or relay serves its numbers on `MONITORING_WORKER_METRICS_PORT` (no
  port by default; bound to `MONITORING_WORKER_METRICS_ADDRESS`, 127.0.0.1),
  under the same rule as `/metrics`. Web processes time database transactions
  (slow after `MONITORING_SLOW_TRANSACTION_SECONDS`, 30) and count unhandled
  exceptions; every process reports pool use; the relay reports dead letters,
  parked events, the oldest pending event, its last pass and failed passes.
  Lines that could not be written are `loki_logs_dropped_total`. Tenant labels
  follow `MONITORING_METRICS_TENANT_LABELS`.
- Parked events are a counter (`outbox_relay_parked_total`, raised at each look
  while any wait) and the present number is `outbox_relay_parked_events`. The
  oldest pending age counts from when the event was written. Job durations have
  their own buckets (`MONITORING_JOB_BUCKETS`, up to an hour). A dropped engine
  is no longer kept by the pool figures, and the worker's port prints nothing
  but the type of an error.
- Monitoring M4: error reports to a Sentry-compatible service
  (`MONITORING_ERRORS_DSN`, extra `errors`) and OpenTelemetry traces
  (`MONITORING_TRACING_ENABLED`, extra `tracing`), both off by default. A report
  holds the exception type, its places and the ids of the work; spans keep a
  fixed set of attributes, SQL only as a fingerprint.
- Calls to outside providers are `integration_requests_total{provider,status}`
  (`monitoring.outbound`); the integrator counts delivery, poll, query and
  provisioning calls. A relay pass inside a job is counted like the relay
  process's own.
- `ModuleManifest.health_sections` (`dotmac_kernel.app_health`): the lines a
  module puts on the administrator's health page. Installation-wide sections are
  shown only where the installation holds one organisation.

Source after the published and tagged `0.1.0a112`. Allocates no version and
proves no publication; protected release authorization remains required.

Source marker `0.1.0a113+dev`. No version is allocated here; the release needs
its own authorization. Prepared with Michael's go of 2026-12-19; merge and
release each still need theirs. The changes below ride in the same release.

No version is allocated here.

### Signed-in person port and `attach_modules`

- `ProductAssemblySpec.person_source` (`dotmac_kernel.signed_in`): an app's own
  sign-in answers every kernel guard. With one bound, kernel cookies and tokens
  are refused, a changing API call needs a Bearer header, read-only people may
  only read, and start-up refuses a changing route with no form-token check or
  header-only guard. Empty: nothing changes.
- `PermissionSpec.sensitive`: never picked up by an "everything" person.
- Audience: `WebFacetMount.accepted_audiences` and
  `ProductAssemblySpec.api_audiences` (at most one) say whose sign-in opens a
  surface. A person of another audience, or of none, is refused; a surface that
  says nothing accepts nobody.
- `dotmac_kernel.attach.attach_modules(app, spec)`: module screens under one
  prefix in an app that builds its own FastAPI.
- A sign-in URL that already has a query gets `&next=`.

### Signed-in person port: closed after review

- **Changed for every app:** an unstated or unknown environment is production.
  State it with `ProductAssemblySpec.environment` or `ENVIRONMENT`
  (`dev`/`development`/`local` or `test`/`testing`/`ci` relax; `staging` and a
  typo now count as production, where they only warned before).
- `attach_modules` needs a `person_source`, `CSRF_ENABLED=true` and a
  `CSRF_SECRET` of its own; only `spec.environment` (not the app's
  `ENVIRONMENT`) can make it non-production. It runs once per app.
- With a `person_source`, every route needs a sign-in guard or an entry in
  `ProductAssemblySpec.unguarded_routes`; websockets are refused. An attached
  part allows only GET and HEAD there.
- An attached part refuses operator facets, operator guards and the operator
  API document (`operator_console=True` admits them), and facet login or entry
  routes. The app's own routes may not use the kernel's sign-in guards.
- App routes that could answer under the prefix are found on every supported
  FastAPI, or the start is refused. `is_attached_path` for the app's exemption.
  The attached part has its own `request.state`.
- `PersonSource` now declares `cookie_names`, is passed `audiences` in
  `identify` and `sign_in_url`, and may give `rate_limit_subject`. It is asked
  before the module's session opens. Every API call needs a Bearer header.
  Flags and permissions must be exactly typed; `on_behalf_of` needs
  `read_only`.

### One main key per application

- New `dotmac_kernel.app_keys` and the `dotmac-app-key` command: `create`,
  `export`, `import`, `rotate`, `rewrite`, `retire`, `check`. `start_check`
  refuses to start a web or worker process whose key is missing or wrong.
- `settings_crypto`: a derived app key becomes the active settings key (older
  keys stay readable), and a SEALED form (`seal_secret`, `open_secret`, HPKE,
  RFC 9180) that only the holder of the private half can open.
- Migration `0042_app_key_check` adds `app_key_checks` (id, check value, public
  half; no key material). `app_user` and `platform_api` may read it.
- Key life: `export` is verified and recorded; `rewrite`/`retire` need it.
  `forget-keys`, `reset-lost`, `pause`, `confirm-restore`, `detach-copy`,
  `publish`. Key folders per role, named by app and installation. Secret
  settings under an app key are bound to their row. `DOTMAC_APP_NAME` is
  required once a key exists, and the image no longer runs as root.

### Module pages inside an app that still has its own

- `dotmac_kernel.host_app`: `host_request`, the app's own request behind an
  attached one, and `module_links`, the module pages a person may open, for the
  app's own menu. The staff page itself takes the app's menu links with
  `dotmac_staff_workspace.install_app_page`; no markup of the app reaches it, so
  it keeps Starter's Content-Security-Policy.
- **Form tokens follow the sign-in, not its cookie**, when a `PersonSource`
  answers with `session_ref`: a form stays valid while the app renews its
  cookies, and stops at the next sign-in. An answer that leads to the sign-in no
  longer replaces the token a browser already holds, in any app.
- `exceptions.StartRefused`: the one exception whose text the log writes. A
  start that fails is logged as such with its cause.
- **Attached with `TENANCY=single`, the one organisation is used whatever the
  Host header says**: the app answers for its host names. `create_app` is
  unchanged.
- An attached production start no longer asks for `PLATFORM_DATABASE_URL`, nor,
  with `TENANCY=single`, for `PLATFORM_ROOT_DOMAIN`. Every secret is still
  required.
- Routes an app adds while it starts are checked against the prefix too.
- An attached part sends its security headers with an unhandled 500 as well, and
  `url_for` in the app no longer finds an attached API route by its bare name.
- Attaching installs the process's audit actions from the assembly. An app that
  registers actions of its own puts them in the assembly, as a manifest.
- **A form belongs to the sign-in that opened it.** A form token in the body must
  come from the present sign-in, also when a script sends the present token in
  the header: a form left open in one tab is refused after another person signed
  in in the other. Its age does not matter then.
- `require_web_permission(code, *also)` needs every code named, and
  `web_deps.page_date` gives a page its date in the organisation's time zone.
- Every error answer carries its code in `X-Error-Code`.
- `module_links(request)` asks the `PersonSource` itself, so an app's own menu
  offers what the pages allow at that moment, and reads capabilities.
- An attached part does not start with `SECURITY_HEADERS_ENABLED` off.
- **Attaching leaves the app's log set-up alone.** Only the lines of Starter's own
  loggers are redacted; they reach the app's handlers as finished text. The root
  and server loggers, exception hooks and error reporting stay the app's, and so
  does their redaction. The text of an exception in Starter's part never travels
  through the app's log. `create_app` is unchanged.

### Migrations

- `remove_record`, `declare_removal`, `declare_subject_rows` and `record_removal.v1` (migration 0043): the one way a binned record and its rows are deleted; the module that owns the bin answers whether it may go (entry, date, holds); the function writes the removal's one audit line.
- The settings verifier accepts the history table without its actor foreign key, which `0039` drops.
- `ActionSpec.counted` and `counts`: a confirmation that states its numbers.
- `0039_role_rights`: `domain_setting_history.changed_by_party_id` no longer
  references `parties`, so an app's own person can save a setting.
- `0038_outbox_relay_process`: the typed claim charges an attempt when it takes
  over an expired lease, and looks each wanted type up in the type index
  instead of sorting the whole due backlog. No new grant.

### Added

- `JobOutcome` moved to `dotmac_kernel.jobs` (durable timers re-exports it), so a
  module can declare a job without importing the runner.
- Child tables follow a deleted record (`ChildTable`, `add_follow_policy`), and
  setting the tenant closes the recycle bin's setting.
- `recycle_bin.any_row_including_deleted`: yes or no whether a statement finds a row, deleted ones included.
- `recycle_bin.RemovalBlocked` (a handler refuses a removal) and `awaits_removal`
  (a row is in the bin and can return).
- `ModuleManifest.plane_notices`: what an application gives up by installing a
  module on a plane, logged when the application is composed.
- `dotmac_kernel.recycle_bin`: deletion marks, the record type contract, start
  checks and delete/restore helpers. PostgreSQL row policies hide deleted rows;
  `dotmac_kernel.migrations.recycle_bin.add_deletion_marks` creates columns and
  policy together. Tenant tables only.
- Route page declarations: `WebPage` and `WebSurfaceContribution.pages`.
  `WebNavItem.label` may be `None` to derive the label from the page, and a
  route that declares a page must not also pass `page_title` to `render()`
  (it is injected from `SurfaceContext.page`). Registration refuses a page for
  a missing or non-GET route, a duplicate page, a label-less nav item with no
  page, a nav label on a declared page, and a duplicate title within a facet.
  New exports: `WebPage`, `ResolvedWebPage`.
- `dotmac_kernel.status_vocabulary` and `ModuleManifest.status_vocabularies`:
  manifest-owned status code to label and tone, built by `create_app` onto
  `app.state` and read through the `status_of` template global. An undeclared
  stored value raises; a plain `Enum` raises `TypeError`; `None` maps to the
  vocabulary's `absent` state when it declares one, otherwise to the
  kernel-owned neutral `unknown`, and the stored string `"unknown"` always maps
  to that same `unknown` state.
- `check_surface_conformance(..., template_dirs=...)` for surface templates that
  reference a composed component namespace.
- `messaging.handlers` (`EventHandlerRegistry`, `HandlerTransport`) and
  `messaging.relay_process`, the relay an application runs beside itself. It
  claims only registered event types, one at a time, and leaves the rest
  pending. `config.RelaySettings` (`OUTBOX_RELAY_*`). As `app_user`, on a
  separate thread, it counts parked events per tenant and purges its own expired
  completion records, never one whose event is still pending or claimed.
- `child_process`: a fresh interpreter in its own process group with declared
  environment, framed messages, deadlines, an optional Linux memory limit, and
  no life beyond its parent.
- `datasets`: the declaration of an exportable, reportable list of records
  (moved from `dotmac-reporting`, which still exports the names).
- `ModuleManifest.datasets` and `installed_datasets()`.
- `ModuleManifest.settings_exempt` was declared twice; one declaration remains.
- `contributions`: module-declared extension points and contributions,
  checked at composition, and `ModuleManifest.event_handlers`, which the relay
  merges with the application's own.
- `TaskSpec` and `Backoff` (`jobs`), `ModuleManifest.tasks` and
  `claimed_event_prefixes`; `JobSpec.lane`, `hard_limit_seconds`, `pausable`.
- `ModuleManifest.claimed_event_types`: event types the module's own consumer
  claims. The relay refuses a handler for one.
- `config.SettingsError`: a bad process setting refuses naming the setting and
  what is expected, never the value (it was a pydantic error carrying it).
- `relay_process` refuses to start when it cannot learn the tenants.
- `Settings.outbox_strict_event_types` (default off): refuse to enqueue an
  event type no manifest declares. Off logs a warning.
- Prerequisite `tenant_settings.v1` (`TENANT_SETTINGS_V1`,
  `verify_tenant_settings`) for `domain_settings` and
  `domain_setting_history`. It proves the
  storage only, not the registered setting specs.
- `require_append_only_login()` (`dotmac_kernel.migrations.verify`), to call at
  start: the connected login can add audit rows and no role it can reach can
  change or delete them, including through the set-aside history table,
  tenant deletion or ownership of the schema.
  `require_append_only_login_or_exit()` is the worker and relay form.
- `dotmac_kernel.tenancy.resolve_single_tenant()` returns the one tenant's id
  and slug and binds them, or raises `SingleTenantError`. Usable without
  `create_app`; accepts the caller's own session. `bound_single_tenant()` reads
  the binding.

### Changed (request sessions)

- **Request sessions commit before the response starts.** On supported FastAPI versions, a kernel request session opened by a route dependency commits what was written before the response starts. Work done while a response body is being produced is committed at the end of the request and is not covered.
  One routed call uses one session per database role. A new
  module `dotmac_kernel.request_sessions` serves `db.get_db`, `db.get_platform_db`,
  `deps.get_db` and `deps.get_platform_db`. A failed commit gives an error and no
  success status, cookie or redirect. Background tasks run after the commit.
  - `get_platform_db` gains an optional `connection: HTTPConnection = None`
    parameter that FastAPI injects; zero-argument calls still work.
  - **Narrowed:** FastAPI 0.118 to 0.120 are refused (range `>=0.111,<0.141,
    !=0.118.*,!=0.119.*,!=0.120.*`). `create_app` also refuses a kernel session
    declared with `scope="function"`, a server-sent-events route that takes a
    kernel session directly, a `frontend(...)` route behind a kernel session, a
    route that takes `DatabaseRuntime.request_session` or
    `platform_request_session` as its dependency, and an application `yield`
    dependency that opens a request session without the helper (best effort).
  - A cancel during the commit is raised after the commit has ended; the session
    is never touched from two threads. A session opened outside a routed call is
    its own session and is not shared with the route.
  - **Widened (small):** while the request is open, after a handler's own commit
    or rollback, later statements see the request's own tenant instead of nothing;
    a guard and a route of one call share one session where they used two. After
    the request ended nothing re-applies the tenant.
  - **Not covered:** writes made by a generator endpoint or inside a streamed body.
  - A start-up probe runs in the lifespan and is exposed as
    `dotmac_kernel.testing.run_save_timing_probe` for adopters' CI.
  - New dependency declaration: `anyio`.
- **The event loop stays free while a request waits on the database.** The tenant
  lookup runs in a worker thread with its own limiter (`TENANT_LOOKUP_CONCURRENCY`,
  default 8), `/health` is `async def`, and the platform pages' form handlers are
  plain functions.

### Changed

- **`dotmac_kernel.db` under a strict database binding serves only
  `conflict_savepoint` (a loosening of one refusal; ADR-0066 amendment).**
  After `bind_database_runtime(..., required=True)`, `import dotmac_kernel.db`
  no longer raises: it builds no engine, claims nothing, needs no
  `DATABASE_URL`, and exposes `conflict_savepoint` (the same object as
  `dotmac_kernel.transactions.conflict_savepoint`). Every other public name
  (`engine`, `runtime`, `get_db`, `get_platform_db`, the sessions,
  `SessionLocal`, `PlatformSessionLocal`, and the rest) raises the strict
  binding `RuntimeError` when asked for, by attribute, `from` import or star
  import. This lets the 31 Starter packages that import `conflict_savepoint`
  from `dotmac_kernel.db` inside a function run in a strictly bound app (ERP
  v2, thin Sub) without a release each; the lasting fix is still to import it
  from `dotmac_kernel.transactions` (minimum kernel a98).
  - **Weakened:** a bare `import dotmac_kernel.db` in a strict app no longer
    raises. Two consequences: a mistaken `kdb.engine` inside a function is found
    when that function first runs, not when the file is imported; and
    `"dotmac_kernel.db" in sys.modules` no longer proves no engine exists (check
    that `engine`/`runtime` are refused). A strict app still can never build or obtain the kernel's engines;
    the import and a strict bind still contend for one lock and exactly one
    wins, in either order. A strict bind after the reference form loaded still
    refuses; a module loaded in the strict form never hands out an engine later
    (including across `importlib.reload`).
  - **Unchanged:** with no strict binding the module is exactly as before:
    engines are built eagerly, the slot is claimed, and the import still costs
    a parseable `DATABASE_URL` (the two import guards are untouched).
  - `session_runtime._claim_reference_runtime_import` (private) now returns
    `False` instead of raising when a strict binding is sealed; the refusal text
    moved to `_refuse_reference_runtime(name)` and names only the requested
    attribute, never a DSN. `__all__` and the public-export catalogue are
    unchanged.
  - **Shipped tooling change:** `dotmac_kernel.public_exports._source_exports`
    (the public-export parser, packaged with the kernel) now also credits names
    bound in the body of a module-level `if` whose condition is a call (the
    atomic claim) and whose `else` defines a module `__getattr__` (directly or
    under `if not TYPE_CHECKING:`). Nothing else is credited: a name bound only
    in the `else`, an `if` with no such `else`, or an `if` whose condition is
    not a call (`TYPE_CHECKING`, `typing.TYPE_CHECKING`, `False`, a version
    test) is still refused. The `dotmac_kernel.db` catalogue entry is
    byte-identical.
- A delivered event keeps its claimed `attempts` (it was reset to 0).
  `record_success` takes `attempts`, default 0, on both planes.
- The relay worker does not run an event whose claimed `attempts` has reached
  `max_attempts`: it settles it `sent` if every handler had completed, leaves it
  leased while one is running, and dead-letters it otherwise.
- A consumer of the typed claim with `batch_size` above 1 charges every leased
  row it did not finish when its process dies; claim one at a time.
- The unfiltered and platform claims are unchanged: an event that kills their
  worker is still redelivered without limit.
- `scripts/run_relay.py` now starts `relay_process` and needs `--assembly`.
- **`TENANCY=single` with an unreadable database now refuses startup in
  production** (a warning elsewhere), instead of starting unchecked. A restart
  during a database outage fails until the database is back.

## 0.1.0a112 — Release inventory

This inventories source after the published and tagged `0.1.0a111` (source
marker `0.1.0a111+dev`). It allocates no version and proves no publication;
protected release authorization remains required.

### Migrations

One new kernel migration ships in this release:

- `0037_definer_search_path_pg_temp` (file
  `20261212_0037_definer_search_path_pg_temp.py`)

### Security

- **Kernel SECURITY DEFINER temp-schema (`pg_temp`) hardening, revision
  `0037_definer_search_path_pg_temp` (CONTRACT CHANGE; every adopter).**
  PostgreSQL searches the temp schema first for relation and TYPE names unless
  `pg_temp` is listed, even under `search_path = ''`, and PUBLIC holds TEMP by
  default, so a role with SQL execution could shadow a type (`uuid`) that a
  definer or its callee resolves and run code as the definer's owner.
  - `public.app_current_tenant_id()` is now fully schema-qualified
    (`pg_catalog.current_setting(...)::pg_catalog.uuid`, returns
    `pg_catalog.uuid`). It stays INVOKER with no `SET search_path` (a
    function-level SET costs per row in RLS policies). Results and
    NULL-on-invalid behaviour are unchanged for legitimate callers.
  - The five relay definers (`claim_outbox_batch`, `settle_outbox_event`,
    `claim_outbox_batch_by_type`, `claim_platform_outbox_batch`,
    `settle_platform_outbox_event`) are re-created with
    `SET search_path = pg_catalog, pg_temp` (pg_temp last) and every relation,
    type and function schema-qualified. Owner, signatures and EXECUTE grants
    are unchanged; PUBLIC EXECUTE is re-revoked; nothing is granted.
  - **Verifier contract change:** `outbox_relay.v1` and `outbox_typed_claim.v1`
    required an EMPTY `search_path`; they now require exactly
    `pg_catalog, pg_temp` and refuse `''`, an unpinned path, and any other
    order. The assembly binding for both prerequisites moves to `0037`.
    A database at 0036 fails the verifier until 0037 is applied. Only the
    canonical stored form `pg_catalog, pg_temp` is accepted: a quoted literal
    (`SET search_path = 'pg_catalog, pg_temp'`) stores one bogus schema name
    and is capturable, so write the SET unquoted.
  - **Adopters must act when they take a112:** Academy (a111/0036), ERP v2 and
    Sub-thin must move their `outbox_relay.v1` and `outbox_typed_claim.v1`
    prerequisite bindings to `0037_definer_search_path_pg_temp`. Otherwise a
    fresh install, or a new requiring revision, fails closed in
    `require_prerequisites` at the first `outbox_relay.v1` consumer. Existing
    databases need 0037 applied before the app starts (the pipeline migrates
    first). `outbox_relay.v1` also requires the schema-qualified
    `app_current_tenant_id()` body from 0037 on.
  - **Alembic bookkeeping after 0037:** (a) adopters that name explicit kernel
    upgrade targets (for example `upgrade 0036_typed_claim_grant`) must move
    them to `0037_definer_search_path_pg_temp`. (b) Upgrade-only paths
    (`upgrade heads` on a database that has never been downgraded) are
    unaffected. (c) After ANY downgrade of a revision whose `depends_on`
    includes the kernel ledger (0018) while the database is at 0037, alembic
    reinstates 0018 beside 0037 and every later upgrade, even `upgrade heads`,
    refuses with "overlaps". Delete the strict-ancestor rows from
    `alembic_version` (rows that are an ancestor of another row) before
    upgrading again.
  - Module definers must treat `record` as capturable: a temp domain named
    `record` captures `DECLARE r record`.
  - Module definers that call `app_current_tenant_id()` or use unqualified
    type names (durable-timers, approvals, ...) are fixed in their own
    modules; they are tracked separately and are not changed here.
  - Release: not bumped or tagged here (next allocated kernel release, a112).
- `setup_logging` sets the `httpx` and `httpcore` loggers to WARNING. `httpx`
  logs every outbound request URL at INFO, query string included, so a
  connector call carrying a query parameter was written to the log. Canary
  tests: `tests/unit/test_log_hygiene_canaries.py`.
- Route checks now walk the EFFECTIVE route set. On FastAPI 0.140
  `include_router` stores a lazy `_IncludedRouter` in `app.routes` that is not
  an `APIRoute`, so every `for route in app.routes: isinstance(route, APIRoute)`
  walk skipped included routes: `route_inventory` came back almost empty and a
  duplicate `(method, path)` (for example a second `GET /health`) was no longer
  refused, as it is on 0.115. One walker,
  `dotmac_kernel.effective_routes.iter_effective_routes`, now backs
  `_validate_route_collisions` (duplicates, reserved roots, `/platform`
  reservation, `web:` naming), `_module_api_keys` (APIRoute-only rule),
  `testing.route_inventory`, `testing.surface_conformance`,
  `api_documentation.documentation_routes`, and the rate limiter's
  `declared_route_templates` / template matching (an included login route no
  longer escapes anonymous rules or falls into a raw-path bucket). Behaviour
  on FastAPI 0.115 is unchanged.

### Breaking

- **Boot-breaking on FastAPI 0.140:** a web surface router that itself uses
  `include_router` is now refused with `RouteCompositionError` naming the
  surface (`owner:code`) and the include prefix. Before, on 0.140 its routes
  were silently neither validated nor mounted. Declare surface routes directly
  on the router. On FastAPI 0.115 `include_router` still flattens and nothing
  at runtime can refuse it, so Starter adds a static, version-independent check
  (`tests/architecture/test_surface_routers_no_include.py`).

### Changed (a stated loosening)

- On FastAPI 0.140 a module `api_routers` router containing a nested
  `include_router` was previously refused at boot (the APIRoute-only check
  tripped on the lazy entry). It is now accepted, and every collision,
  reserved-root, `/platform` and guard check is applied to its effective
  routes, as on 0.115.
- Out of scope: 0.140 low-priority `router.frontend()` routes are not part of
  the effective route set walked here; no Starter module uses them.

## 0.1.0a111 — Release inventory

This inventories source after the published and tagged `0.1.0a110` (source
marker `0.1.0a110+dev`). It allocates no version and proves no publication;
protected release authorization remains required.

### Migrations

Two new kernel migrations ship in this release, in order:

- `0035_outbox_typed_claim` (file `20261125_0035_outbox_typed_claim.py`)
- `0036_typed_claim_grant` (file `20261125_0036_typed_claim_grant.py`)

### Breaking

- Inactive parties can no longer authenticate. `deps.authenticate_request`
  returns `None` for a party with `Party.is_active` false (bearer and cookie
  alike), and `authorize_party` is false for an inactive party even if it still
  holds grant rows. The reference login sends an inactive party down the
  constant-work miss path (`Invalid credentials`).
- `ProductAssemblySpec.surface_selection=None` is a FATAL startup error in
  production (a warning elsewhere). Every production assembly must state its
  selection explicitly (`SELECT_ALL` says "everything").
- Migration `0036_typed_claim_grant` grants EXECUTE on
  `public.claim_outbox_batch_by_type(text, integer, integer, text[])` to
  `outbox_dispatcher`. This is a new privilege grant, narrower than the
  all-types claim that role already holds; no table or column privilege is
  granted and PUBLIC has no EXECUTE.
- Release note for migration `0035_outbox_typed_claim`: it builds
  `ix_outbox_events_type_available` without CONCURRENTLY, so the build briefly
  blocks writes to `outbox_events`. Run the upgrade in a quiet window.

### Added

- Pre-tag follow-up to the surface contract (R0 delta). `surface_selection=None`
  is a warning in development and a FATAL startup error in production; every
  consumer adds an explicit selection in the PR that bumps its kernel pin (census:
  `docs/inventories/surface-selection-census.md`). Contract-1 and kernel built-in
  surfaces are exempt from the reserved-root rule by their registered flags, not by
  a route-name substring; the module code `kernel_platform` and the contract-2
  surface code `legacy` are refused. Job handlers must live in `dotmac_<code>`
  (or the new `ModuleManifest.job_package`). The reserved-path check now also covers
  module `api_routers` under `/docs`, `/redoc`, `/openapi.json`, `/static`, and
  `/platform` when enabled; `/api/...` and `/health/...` stay allowed for modules.
  `/platform` is the operator plane: a module API enters it only by assembly
  declaration (`ProductAssemblySpec.platform_api_modules`), only behind
  `require_platform_admin` (matched by identity) and only on a static first
  segment the kernel's platform routes do not use. A module API route named
  `web:...` is refused, and the root check no longer depends on a route name.
  `job_package` may not name the kernel or another module's `dotmac_*` package. An exact `/health` twin is refused by the duplicate
  check.
- `dotmac_kernel.jobs` adds `JobSpec` and `ModuleManifest.jobs` (module contract
  2 only): code, handler import path, explicit plane, interval or five-field
  cron cadence, max attempts, backoff, `concurrency='single'`. `ModuleRegistry`
  refuses a duplicate code within a module, a malformed cadence, and a handler
  that does not import or accept `(session, scope, run_context)`; it exposes
  `jobs()` for the runner (`jobs(module_planes=...)` filters by installed planes). Declaration only: the runner lands in
  `dotmac-durable-timers`. Additive; contract-1 manifests are unchanged.
- `ProductAssemblySpec.surface_selection` (`dotmac_kernel.surface_selection`:
  `SurfaceSelection`, `SELECT_ALL`, `SurfaceSelectionError`). An assembly lists
  the `(module, surface)` pairs and the module API-router sets it serves;
  a module or surface that is not listed adds nothing (routes added inside a
  listed one still mount; see the R0 note below), and an entry naming an absent
  module, surface or router set refuses the boot. `None` (default) keeps today's
  behaviour and logs a warning; `SELECT_ALL` states "everything" explicitly. The
  reference assembly selects `SELECT_ALL`.
- `create_app` now mounts contract-2 surfaces of a facet whose `url_prefix` is
  `/` (previously FastAPI refused the `/` include prefix at boot).
- `dotmac_kernel.testing.surface_conformance`: the module-author conformance kit
  (two-prefix boot, guard on every route, CSRF on mutations, named-route
  navigation, no absolute template URLs, template namespace isolation), run over
  Template Studio in the reference tests.
- Ledger rows (allocation only, no source) for the Wave 0 / D3 stateful modules
  `staff_loans`, `leave`, `leases`, `attendance`, `hr_lifecycle`, `performance`,
  `recruitment`, `employee_relations`, `calendar`, `fleet`, `help_centre`,
  `webhooks`, `notifications`, `reporting` and `custom_fields`; `MIGRATION_OWNER_LEDGER_DIGEST` restamped.
- `public_exports.json` regenerated with `derive_public_exports`: adds
  `dotmac_kernel.jobs`, `dotmac_kernel.surface_selection` and
  `dotmac_kernel.testing.surface_conformance`, and the top-level names
  `JobSpec`, `JobSpecError`, `SELECT_ALL`, `SurfaceSelection`,
  `SurfaceSelectionError`.
- R0 review fixes (2026-11-25). Selection granularity is stated honestly: a new
  module or surface adds nothing, but a new route inside a selected module or
  surface mounts, so each assembly commits a route-inventory snapshot test
  (`dotmac_kernel.testing.route_inventory`); named router sets are a known later
  item. Contract-1 `web_routers` mount only when `(module, "legacy")` is
  selected. `create_app` refuses duplicate `(method, path)` routes and surface
  routes under `/health`, `/docs`, `/redoc`, `/openapi.json`, `/static`, `/api`
  (and `/platform` when enabled); an empty v2 route path is refused. The
  conformance kit requires the kernel permission (or machine-scope) dependency by
  function identity, checks `api_routers`, takes `public_routes=`, and no longer
  exports `AUTH_GUARD_NAMES`. A PLATFORM `JobSpec` requires declared platform
  tables, `ModuleRegistry.jobs(module_planes=...)` filters by installed planes,
  and handlers must be plain synchronous functions in the declaring module's own
  package (not coroutines, classes, the kernel, the stdlib or another module).
  Ledger rows added for `notifications`, `reporting` and `custom_fields`.
- NOTE: `surface_selection=None` is a warning outside production and already a
  fatal startup error in production (see the R0 delta entry above); it is
  expected to refuse everywhere at the next contract generation. Every
  `ProductAssemblySpec` consumer adds an explicit selection in the PR that bumps
  its kernel pin.
- `dotmac_kernel.delivery_providers` publishes the `email.send.v1` payload
  contract for the delivery domain: `EMAIL_SEND_CAPABILITY_ID` and
  `EMAIL_SEND_COMMAND_SCHEMA` (one rendered message: `dispatch_id`, `address`,
  `text`/`html`, `subject`, the five allowlisted `headers`, attachments by
  reference). Definition only: the kernel does not import `dotmac-integration`
  and installs nothing; the composing assembly declares the contract (owner
  `starter/delivery`, command schema, no result schema) and a connector claims
  its digest. Pinned digest
  `b746eb0073de9d148cc659dd3e7282a19d40e1e0296ade4a8ec8223ba651be52`, tested in
  `tests/unit/test_email_send_contract.py`. A schema change is a new `.vN` id.
- **`Party.is_active` is honoured at authentication** (review R3 Q1).
  `deps.authenticate_request` returns `None` for an inactive party (bearer and
  cookie share the seam), `deps._holds_any_role` joins `Party` and requires
  `is_active` (so `authorize_party` is false for an inactive party that still
  holds grant rows), and the reference `app.features.auth.service.login` sends
  an inactive party down the existing constant-work miss path (one dummy
  verification, identical `Invalid credentials`) under the party `FOR UPDATE`
  lock, so a login racing a deactivation re-reads `is_active` and issues no
  session. Behaviour change: a deactivated party can no longer authenticate.
- **`ModuleManifest.runtime_requires`** (R3 Q3), appended last. Legal ONLY on a
  stateless module (a stateful module is refused); validated like `requires` and
  included in the overlap check. The refusal of `requires` on a stateless module
  and every migration gate are unchanged. `ProductAssemblySpec.prerequisite_bindings`
  (keyword-only) carries the SAME tuple the migration environment installs;
  `create_app` resolves every ENABLED module's `runtime_requires` through it (no
  environment variable at app runtime) and refuses to boot when bindings are also
  installed process-wide and differ. `migrations.verify.require_runtime_prerequisites`
  proves those effects against the live database; the reference `alembic/env.py`
  calls it after the upgrade, so a deploy refuses a database lacking what a
  stateless module calls. Adopters call it the same way.
- **`dotmac_kernel.identity_admin`** and prerequisite **`identity_admin.v1`**
  (`IDENTITY_ADMIN_V1`, `verify_identity_admin`; the reference assembly binds it
  to `0025_session_provenance`). Governed commands `create_person`,
  `ensure_grant`, `find_party_normalized_email`, `lock_grants`, `lock_parties`,
  `remove_grants`, `revoke_party_sessions`, plus `set_party_active` (the one
  governed writer of `Party.is_active`, under the held party lock) and
  `create_tenant_role` / `rename_tenant_role` (refuse a slug a declared
  permission binds through `default_roles`). They enforce Party-first lock order
  (`lock_parties` once per scope), refuse drift, a non-normalised email, a grant
  to an inactive party, and lock the session cohort before revoking it. The
  verifier proves the exact `app_user` privileges, including roles INSERT and
  UPDATE of `parties.is_active` and `roles.name`. The frozen `identity_storage`
  primitives stay frozen with empty module-caller sets. Additive; no root export
  changes. Deviation from R3 Q3.2, recorded: audit actions and the leaver
  composite stay in the calling module for Wave 0.
- **Event-type-filtered outbox claim** (R2 F1). New
  `messaging.relay.claim_batch_by_type(db, *, worker_id, event_types, policy)`
  (a separate function: `claim_batch` is unchanged and takes no filter, so a
  `None` list can never mean "all types"), It calls the SECURITY DEFINER
  `public.claim_outbox_batch_by_type(text, integer, integer, text[])`
  (migration `0035_outbox_typed_claim`, with the partial index
  `ix_outbox_events_type_available`), which applies the existing claim's
  predicate plus `event_type = ANY(...)` to BOTH arms, so a foreign event is
  never leased, even a stale-claimed one. New prerequisite
  `outbox_typed_claim.v1` (`verify_outbox_typed_claim`: signature, SECURITY
  DEFINER, empty search_path, owner, EXECUTE for `outbox_dispatcher` only), bound
  to `0036_typed_claim_grant`; `outbox_relay.v1` is unchanged. **Policy change:**
  `0036_typed_claim_grant` grants EXECUTE on it to `outbox_dispatcher` (narrower
  than the all-types claim it already holds). The worker gains `run_once_by_type`
  / `run_forever_by_type` with a REQUIRED `event_types` (MAPPED to
  `outbox_typed_claim.v1`; `run_once`/`run_forever` take no filter, so `None`
  cannot mean every type). `create_tenant_role`/`rename_tenant_role` refuse when
  the permission catalogue is not installed (a CLI or job process).
  **Release note:** `0035` builds `ix_outbox_events_type_available` without
  CONCURRENTLY, so the build briefly blocks writes to `outbox_events`; run it in
  a quiet window.

## 0.1.0a110 — Release inventory

This inventories source after the published and tagged `0.1.0a109` (source
marker `0.1.0a109+dev`). It allocates no version and proves no publication;
protected release authorization remains required.

### Migrations

Three new kernel migrations ship in this release, in order:

- `0032_communication_dispatches` (file `20261118_0032_communication_dispatches.py`)
- `0033_receipts_append_only` (file `20261119_0033_receipts_append_only.py`)
- `0034_receipts_platform_append_only` (file
  `20261119_0034_receipts_platform_append_only.py`; its Alembic revision id is
  `0034_receipts_platform_ro`)

### Operating caveat (K-8 relay worker)

Do not run the K-8 relay worker (`DispatchRelayTransport`) on a tenant whose
outbox carries event types other than `delivery.dispatch.v1` until M2 (a
type-scoped claim or router) ships. `claim_batch` claims every event type, the
transport raises `DeliveryTerminal` for any type other than
`delivery.dispatch.v1`, and the worker dead-letters that event at once. Other
packages' outbox events on such a tenant are therefore claimed and
dead-lettered immediately, not left for their own relay.

### Breaking

- Delivery receipts in `communication_deliveries` are append-only for both
  application roles. Migration `0033_receipts_append_only` revokes UPDATE and
  DELETE from `app_user`; migration `0034_receipts_platform_append_only`
  (revision `0034_receipts_platform_ro`) revokes UPDATE and DELETE from
  `platform_api`. Any adopter that updates or deletes receipt rows fails after
  upgrading. Tenant deletion still cascades through the foreign key.

### Added

- Generic relay transport for `delivery.dispatch.v1` (ADR-0006 § 5g, K-8, S10).
  New submodule `dotmac_kernel.delivery_relay`: `DispatchRelayTransport` loads
  the dispatch (id-only payload, tenant session, fingerprint re-verified), runs
  attachment resolvers lazily from an `AttachmentResolverRegistry` (keyed by
  `AttachmentRef.kind`), calls `delivery_providers.send`, maps the outcome
  (accepted -> `sent` and projection hooks; suppressed -> `suppressed`; deferred
  -> K-4 reschedule; receipt `failed` -> retry with its receipt kept; rejected,
  bounced, complaint -> dispatch `failed`; unknown -> terminal) and runs
  `ProjectionHookRegistry` hooks after an accepted send. Both registries use the
  install/active pattern (`install_attachment_resolvers`,
  `install_projection_hooks`, `active_*`); a worker that never installed one is
  refused, not treated as empty. Projection hooks must be idempotent (a hook
  failure retries only the hooks, never the send). Additive; no migration.
- `requeue_dead_dispatch(..., acknowledge_possible_duplicate=False)`: a dead dispatch whose provider outcome was unknown (newest audit row, or a `terminal:` dead outbox marker if the row was lost) is refused unless the operator passes the flag (CLI `--accept-possible-duplicate`); recorded in the requeue audit row.
- Entry fixes for K-8. Exhausted attempts and the deferral bound now move the
  DISPATCH to `dead` as well as the outbox row (`DeadLetterAware.dead_letter`,
  run by the worker and committed before the row is settled; if it fails the
  row is left claimed and reclaimed), so S8's requeue-dead works on it.
  `DeliveryOutcomeUnknown` (an adapter could not tell whether the provider took
  the message) and `DeliveryTerminal` (a transport verdict: dead-letter now, no
  retry) are new in `dotmac_kernel.delivery`; the worker dead-letters on
  `DeliveryTerminal` at once, uncharged. An unknown outcome is never retried
  (a retry can double-send): the dispatch goes `dead` and one
  `communication.dispatch.outcome_unknown` audit row (new Kernel audit action)
  records it for the operator. New helpers: `delivery_dispatch.settle_dispatch`,
  `relay.record_dead_letter`, `relay.failure_dead_letters`,
  `relay.deferral_dead_letters`. `SmtpOutcomeUnknown` in `dotmac-delivery-smtp`
  is now a `DeliveryOutcomeUnknown`.

- `dotmac_kernel.consent.restore_transactional(db, tenant_id, *, channel, address)`
  (K-7): locks a suppression row (`FOR UPDATE`) and downgrades scope `all` ->
  `marketing`, keeping the row, reason, note and provenance (never deletes).
  Raises `ConsentError`, changing nothing, for an erasure row or an
  already-marketing-only row. Additive. The K-7 operator screens ship as
  kernel packaged templates under `admin/comms/`.

- K-6 follow-up: kernel migration `0034_receipts_platform_ro` revokes UPDATE and
  DELETE on `communication_deliveries` from `platform_api` (the `app_user` side
  was `0033`). Privilege tightening only; down restores the grant. Nothing
  running as `platform_api` reads or writes the table (the platform relay worker
  uses that session for outbox delivery but never touches receipts); tenant
  deletion still cascades through the foreign key. Receipts are now append-only
  for both application roles.

- Delivery deferral, audited dead-dispatch requeue and append-only receipts
  (ADR-0006 § 5g, K-4, K-5, K-6). Kernel migration `0033_receipts_append_only`
  (privilege tightening only; down restores the 0020 grant).
  - K-4 `dotmac_kernel.delivery.DeliveryDeferred(reason, retry_after=None)`: a
    provider (or admission hook) raises it for a hold such as a mail gate. No
    receipt is written. The relay worker routes it to the new
    `messaging.relay.record_deferral`, which reschedules the outbox event
    WITHOUT charging a relay attempt (`attempts` is passed back to
    `settle_outbox_event` unchanged). Deferral is bounded by
    `RelayPolicy.max_deferrals` (default 288; with the 300 s default delay that
    is 24 h, and a holder's `retry_after` is clamped to
    `[min_defer_seconds, max_defer_seconds]` = 30 s..1 h). Past the bound the
    event is dead-lettered (`dead`, attempts unchanged) so a permanent hold
    surfaces instead of looping silently. The run length is carried in the
    existing `last_error` column as `deferred:<n>: <reason>` (no schema or
    outbox-prerequisite change; a failure or success resets it). `ClaimedEvent`
    gains `last_error` and a `deferrals` property; `claim_batch` selects
    `last_error`. `dotmac-delivery-smtp`'s `SmtpAdmissionRefused` is now a
    `DeliveryDeferred` (it needs this kernel release; the declared floor is not
    raised here). Operator notes: a hold longer than `max_deferrals` x delay
    (about 24 h at the defaults) still dead-letters held mail, so an adopter's
    runbook must size `max_deferrals` to its longest planned hold; and an
    admission hook must RETURN a hold reason (so the provider raises
    `DeliveryDeferred`), not raise: a raise is charged as a failure.
  - K-5 `dotmac_kernel.delivery_requeue.requeue_dead_dispatch(db, tenant_id, *,
    dispatch_id, actor_id, reason, ...)` (audit `actor_type` is the literal `user`) and
    `scripts/requeue_dead_dispatch.py` (dry run by default, `--apply` to
    commit; a still-pending dispatch exits 3 and is never reported as
    success). One dispatch, tenant-scoped, idempotent (dead -> pending under a
    row lock; a repeat returns `requeued=False`), with one
    `communication.dispatch.requeued` audit row (a new kernel-owned audit
    action) naming actor and reason and never the address or body, and a new
    id-only `delivery.dispatch.v1` event (the dead event stays as evidence).
    It refuses a suppressed address, a dispatch with a final (non-`failed`)
    receipt, a redacted or non-dead dispatch; it does not clear consent, and
    `send` re-checks both at delivery.
  - K-6 migration `0033_receipts_append_only` revokes UPDATE and DELETE on
    `communication_deliveries` from `app_user`. No kernel path updates or
    deletes a receipt (`record_receipt` only inserts); tenant deletion still
    cascades through the foreign key. `platform_api` is tightened separately
    by migration `0034` (see the follow-up entry above).

- Dispatch identity (ADR-0006 § 5g, K-3): kernel migration
  `0032_communication_dispatches` (additive; down drops the table only while it
  is empty and refuses otherwise) and `dotmac_kernel.delivery_dispatch`.
  `communication_dispatches` holds the product-supplied idempotency key
  (UNIQUE per tenant), the rendered S6 snapshot, its content fingerprint and
  template provenance (`template:<key>` or `legacy:<source>`), a status that
  includes the history-only state for imported legacy keys, `available_at`, and
  `terminal_at` / `redacted_at` for the later post-terminal body redaction
  (fingerprint and provenance are kept; the redaction job is not in this
  change). Tenant RLS with FORCE. `app_user` holds SELECT, INSERT and
  column-level UPDATE on outcome/redaction columns only (no DELETE);
  `outbox_dispatcher` and the Academy lab-worker role hold nothing.
  - `create_dispatch` inserts the identity and enqueues a `delivery.dispatch.v1`
    outbox event whose payload is only `{"dispatch_id": ...}`, in the caller's
    transaction. A duplicate `(tenant, key)` returns the existing dispatch and
    enqueues nothing (`ON CONFLICT DO NOTHING` plus read-back).
    `find_dispatch_by_key` is the domain lookup. `import_history_key` and
    `import_pending` are the D7 carry-forward primitives (history-only, never
    enqueued; pending content kept byte-for-byte with `legacy:` provenance).
    `load_dispatch` rebuilds the `OutboundMessage` and refuses a fingerprint
    mismatch, a history-only row or a redacted row.

- Reserve `money_flows` / `mod_mflows` / `mf` / branch `money_flows` for the
  tenant-plane money-flows composition package before its release. This
  reservation installs no module, moves no data and transfers no writer
  authority; the published a109 release remains unchanged.

- `dotmac_kernel.delivery_providers.OutboundMessage` gains optional `text` and
  `html` parts (each at most `MAX_PART_BYTES`, 1 MiB, UTF-8), an allowlisted
  `headers` mapping and `attachments`, a sequence of the new
  `AttachmentRef(kind, ref, filename, content_type)` (a reference, never bytes;
  resolved at delivery time by a later work package, see the "K-8 resolver
  contract" in the module docstring).
  - Headers: `Reply-To` (exactly one mailbox), `In-Reply-To` (one msg-id),
    `References` (msg-ids), `List-Unsubscribe` (comma list of bracketed https or
    mailto items) and `List-Unsubscribe-Post` (exactly `List-Unsubscribe=One-Click`,
    which also requires an https item). `mailto:` items allow only a `subject=`
    field and no escaped control characters; https hosts must be DNS names, not
    IP literals. `Reply-To` is validated as the exact string sent: a bare
    addr-spec or `phrase <addr-spec>`, with no comments, encoded words, routes or
    trailing text. Anything else, and any control,
    non-ASCII or oversized value, is refused. `Message-ID` is not caller-settable.
  - Attachments: at most 10; filenames are NFC-normalised, must be portable
    bare names (reserved names and forbidden characters are also checked on the
    NFKC form) and must end in an extension that matches the content type; `content_type` must be in `ALLOWED_ATTACHMENT_CONTENT_TYPES`
    (pdf, png, jpeg, gif, plain, csv, calendar).
  - `html` and `headers` are email-only.
- `request_fingerprint` v2: a legacy-shaped message (text part only) hashes the
  exact v1 payload, so existing receipts still replay; a message using html,
  headers or attachments hashes a canonical-JSON payload carrying `"v": 2`.
  Receipts store only the digest, so no migration is needed.
- `send` refuses (`DeliveryError`, no consent check, no provider call, no
  receipt) a message needing html or attachments from a provider that has not
  declared `FEATURE_HTML` / `FEATURE_ATTACHMENTS` in `message_features`, or
  carrying a header whose name the provider has not declared in
  `message_headers`, so a single-body adapter cannot silently drop them. A
  malformed declaration (`None`, a string, non-strings) is a `DeliveryError`. A
  replay of an existing receipt is unaffected. New public names:
  `AttachmentRef`, `ALLOWED_HEADERS`, `ALLOWED_ATTACHMENT_CONTENT_TYPES`,
  `MAX_PART_BYTES`, `FEATURE_HTML`, `FEATURE_ATTACHMENTS`. No migration; no
  version is allocated.

### Changed

- `OutboundMessage.body` is now `str | None` (adapters annotating it as `str`
  are affected). `body` and the new `text` are normalised to one value; an
  html-only message has both `None`. `body=None` without `text`/`html`, a
  non-string `body`, and differing `body`/`text` are refused at construction.
  `dataclasses.replace(m, body=...)` alone now raises when `text` is set (see
  `COMPATIBILITY.md`).
- `subject` is refused at construction if it contains a control character
  (Cc: CR, LF, NUL, VT, FF, FS, NEL, tab), a line/paragraph separator, a lone
  surrogate or a bidi embedding/override/isolate control (U+202A-202E,
  U+2066-2069). Format characters (ZWJ, ZWNJ, soft hyphen, RLM) and unassigned
  code points (newer emoji) stay allowed. Subjects with CR/LF were previously
  accepted.
- `body` (and `text`/`html`) over 1 MiB of UTF-8, and any part containing a lone
  surrogate, are refused at construction; both were previously accepted.

### Fixed

- `dotmac_kernel.delivery_providers.send` no longer replays a `failed` receipt
  when every receipt for the dispatch is `failed`. `failed` is the adapter's
  transient, retryable verdict, and replaying it meant a direct or handler
  caller that persisted a `failed` receipt could never retry that dispatch. Such
  a dispatch now allows a fresh attempt that re-checks consent and appends its
  outcome as a new receipt. If any receipt for the dispatch is not `failed`
  (`accepted`, `delivered`, `rejected`, `bounced`, `complaint`), the newest such
  receipt still replays, so a late asynchronous `failed` webhook cannot reopen
  a dispatch the provider already took. A fingerprint mismatch is still refused.
  Adapter contract (documented on `send`): an adapter that cannot tell whether
  the provider accepted the message must raise, or return `failed` only when the
  provider honours the `dispatch_id` idempotency key. On the relay path a
  transport raise already rolls back the tenant transaction, so this change does
  not by itself make transient retry work end to end through the handler/relay
  seam; that remains open and is tracked by later delivery work (requeue,
  deferred outcome, append-only receipts). No public signature changes; no
  version is allocated.

## 0.1.0a109 — Release inventory

This inventories proposed source after the published and tagged `0.1.0a108`
(source marker `0.1.0a108+dev`). It allocates no version and proves no
publication; protected release authorization remains required.

### Added

- Shared pagination and lifecycle page components, including invitation and
  password-reset presentation. Product route, token, mail and transaction
  authority remains with each consumer.
- Public per-render product filters through isolated template overlays, with
  canonical filter collision refusal and no shared bytecode-cache writes.
- Portable request-feedback assets and toast presentation using the existing
  CSP-compatible Alpine build and fixed generic HTMX failure messages.

- Audit coordinate canary: `write_audit_event` and `write_platform_audit_event`
  refuse, with the typed `AuditDetailsCoordinateError`, any `details` document
  that carries a coordinate-like key (`lat`, `lng`, `lon`, `latitude`,
  `longitude`, `coordinates`, `geo`, `point`; case-insensitive, exact) at any
  depth, before anything is added to the session. The error names key paths and
  never values. Nesting deeper than `AUDIT_DETAILS_MAX_DEPTH` is refused rather
  than skipped. **Adopter note:** a product that records a position in audit
  details now fails at the write; record an opaque reference instead. The
  Starter census found no in-repo producer.

- Per-route anonymous rate limit: `ANONYMOUS_RATE_LIMIT_ROUTES` (route
  templates, optional method prefix), `_REQUESTS`, `_WINDOW_SECONDS`, `_STORE`.
  Keyed on the trusted-proxy client address from request evidence (transport peer
  when none is declared), never on a forwarded header from an untrusted peer.
  Shared `PostgresRateLimitStore` over new table `rate_limit_buckets` (kernel
  migration `0031_rate_limit_buckets`, additive). Production refuses the
  in-memory store at `create_app` and in `validate_settings`; a store failure
  returns 503, never an unlimited route. **Adopter upgrade:** inert unless routes
  are declared; apply 0031 before declaring any. See COMPATIBILITY.md.
  Review hardening: the limiter counts on its own bounded pool
  (`DatabaseRuntime.bounded_platform_session`), shed by the global limiter first
  and an in-process blocked-key cache; the stored key is an HMAC under
  `ANONYMOUS_RATE_LIMIT_KEY_SECRET`; every declared rule must match a route
  (production refuses to start otherwise, mounts included); production also
  refuses declared rules when the assembly declares no request evidence.

- Resource API kit and idempotent import (ADR-0079): `dotmac_kernel.resource_api`
  and `dotmac_kernel.source_import`. The cursor codec, a changes feed fenced by
  the database clock and the oldest open PostgreSQL transaction, the tombstone
  envelope, the completeness summary with a `since` re-read path and
  `verify_period`, the exact-scope resource declaration (read and import-write
  never share a key; contact fields stripped at any depth; tenant checked), the
  DB stamping-trigger DDL helper, and the idempotent import verdict helper over
  the existing idempotency ledger (advisory-locked per reference, flat id-map
  results). No table, migration or route is added.

### Changed

- **Client address derivation (behaviour change, security fix).**
  `TrustedProxyPolicy.client_address` no longer takes the LEFTMOST
  `X-Forwarded-For` entry, which the client controls because a proxy appends
  (the kernel nginx renderer uses `$proxy_add_x_forwarded_for`). It walks the
  chain from the right, skips trusted hops, and returns the first untrusted hop
  after checking that it is a bare IP address. An unreadable entry or an
  all-trusted chain returns the transport peer. Repeated `X-Forwarded-For` lines
  are joined in order instead of last-wins. The same value feeds the rate limit,
  the request-evidence log/audit `client_address`, so those now record the
  proxy-observed client, not a client-supplied one. The rate limit additionally
  keys IPv6 clients by their /64.

### Fixed

- Stale pagination offsets now describe the actual empty result and provide a
  route back to the last valid page without rewriting the requested offset.

Hosted source checks and consumer runtime proofs are required before these
surfaces can be claimed as qualified or adopted.

## 0.1.0a108 — Release inventory

Add immutable `InlineScriptHashV1` and route-bound `BrowserDocumentPolicyV1`
declarations to the existing browser composition/security owner. This inventory
does not itself allocate a successor or authorize adoption. Preserve global CSP tightening and
all unrelated response policy; no unsafe-inline/eval or path-prefix exceptions.
The initial source gate targets FastAPI 0.140.13 and Starlette 1.10.0;
other runtime pairs fail construction. Hosted CI owns runtime qualification.
Refusal canaries cover route/authentication boundaries, teardown errors, replay,
concurrent policy isolation, downstream CSP intersection and API-only assembly.
Protected release authorization, verified publication and consumer admission
are separate gates; this source inventory does not replace them.

## 0.1.0a107 — Release inventory

This inventories the proposed identity-lifecycle and account-writer successor
to verified `0.1.0a106` (source marker `0.1.0a106+dev`). It allocates no
version and proves no publication or product adoption; protected release
authorization and independently verified artifacts remain required.

### Added

- A distinct purpose-bound invitation create command in the same assignment
  owner, preserving the existing role-required command and genuine roleless
  invitation acceptance. Product token authority and installed adoption remain
  qualification gates.
- Authenticated account-wide password change in the same owner, preserving one
  new hash across all aliases and existing account cleanup effects, with a
  method-scoped authority/CAS/audit port. Hosted and installed qualification and
  Academy activation remain pending; portable tests are authored, not run.
- Bounded historical identity transfer on the caller's `app_admin` Connection,
  preserving identity, credential, session, grant and historical audit material.
  Current maintenance audit attribution stays separate from copied history.
- The forward credential `(tenant_id, id)` key and tenant-qualified references;
  published migration history is unchanged.
- Account-reset completion and authorized supplied-password creation/selected
  replacement in the existing `CredentialLifecycle`, with explicit product
  authority, store and current-actor audit ports and settings-backed policy.
  Existing secret-free provisioning and verification behavior is retained.
- Hosted whole-graph Kernel/Learning replay using a distinct empty PostgreSQL
  database, plus authored rollback, privilege, preservation and assignment
  canaries. Source preparation is not execution evidence or product activation.
- Account identity writers (external-identity finalize/bind/disable, identity
  storage and the reference login/logout paths) serialize on the owning Party
  before any child rows, with session cohorts locked in identifier order;
  distinct-Party same-subject conflicts still arbitrate through the trusted
  PostgreSQL 23505 constraint. Public signatures and behavior are unchanged.
  The conflict-savepoint guard tolerates ORM savepoint inactivity only at
  physical release; body-phase, clean-pending-entry and root-identity refusals
  are unchanged. Hosted evidence landed with #907 (unit 18,556 and
  integration 4,033 green on `22d3bdf6`, requalified unchanged at `df905bf5`).

### 2026-10-19 source amendment: historical identity comparison

The future, UNALLOCATED/UNRELEASED Kernel V4 source adds
`dotmac_kernel.migrations.identity_history.verify_identity_history(connection,
rows, expected, operation, receipt, *, assembly_versions=None,
module_registry=None, module_versions=None, prerequisite_bindings=()) -> None`.
Academy's historical importer is the matching consumer. It compares all eight
original source families against all nine populated canonical targets and the
exact current import audit cohort. It reuses the importer's projections and
catalog predicates, with a separate catalog-only preflight; ordinary import
still requires empty targets. No writes, audit append, transaction control,
material output, public capture DTO or adoption authority is introduced.

JSONB raw text compares inside PostgreSQL without Python numeric decoding;
ordinary JSON uses the existing serializer. Both current audit times must equal
the same root's `transaction_timestamp()`. All target keys and values, including
outside-tenant extras, are checked. Catalog verification has the importer's
existing bounded scope: reflected FK endpoint/delete checks are not a full
constraint-name/update/match/deferrability/RI fingerprint. A004's exact incoming
retained FK/RI and parent-key proof remains separate.

This paired source has authored hosted canaries, not executed qualification.
The partial capsule requires the genuine full pinned migration baseline and
installed owner composition. Published106 does not supply this future API.
Fresh genesis, a004/a005, commit/runtime custody, Integration/ERP evidence and
forward recovery remain pending; no whole-product adoption is claimed.

## 0.1.0a106 — Release inventory

This inventories the proposed request-evidence and audit-history successor to
verified `0.1.0a105`. It allocates no version and proves no publication or product
adoption; protected release authorization and independently verified artifacts
remain required.

### Added

- Public `TENANT_AUDIT_LOG_V1` (`tenant_audit_log.v1`) and
  `verify_tenant_audit_log` describe and inspect the existing tenant audit
  history, forced tenant RLS and effective append-only online privileges. Starter
  binds the effect to `0029_audit_history_shape`; no audit DDL or writer changes
  are introduced. Consumer conversion awaits a sufficient published Kernel and
  installed qualification; existing frozen callers remain unchanged.
- Reserve `learning` / `mod_learning` / `lr` / branch `learning` for the
  Academy-sourced reusable learning domain before its module source is added.
  This reservation installs no module, moves no data and transfers no writer
  authority; the published a105 release remains unchanged.
- Shared migration configuration helpers select explicitly supplied owner
  material, refuse blank values, and allow only an explicitly supplied fallback.
  The Alembic configuration writer preserves percent-encoded URLs without
  importing an engine, session owner or settings inside the helper. The
  reference migration adapter uses these same helpers; runtime database
  authority is unchanged.
- Optional typed `RequestEvidenceConfigurationV1` in the product assembly
  selects Kernel's request-evidence context instead of the legacy request
  metadata writer. Non-writing observation remains available, and omission
  preserves the existing composition.
- Authenticated platform attribution is bound on the ASGI request task after
  authentication completes, so downstream request evidence does not rely on
  threadpool context changes propagating back to its caller. Attribution is
  evidence of authentication, not a grant of authorization or tenant scope.

### Fixed

- Tenant audit history can preserve an unknown persistence timestamp and an
  `entity_type` up to 160 characters. Additive revision `0029_audit_history_shape`
  widens the existing storage without rewriting any row or published migration.
  Ordinary audit writes retain their server-assigned persistence time and
  attribution/action validation. This is a destination contract prerequisite;
  no historical import, product adoption or operational handoff is asserted.
  Downgrade refuses rows that the predecessor cannot represent.

## 0.1.0a105 — Release inventory

This section inventories the source proposed for the next numeric alpha after
the published `0.1.0a104` tag. Its presence allocates no version and proves no
publication. Exact protected authorization, verified artifacts, the annotated
tag and the permanent verification record establish any eventual release.

### Added

- **Fresh validated settings reads.** `settings_resolver.resolve_strict` uses
  the registered spec, normal scope chain and installed profile defaults,
  bypassing both cache and ORM identity-map values. An unusable winning row
  refuses instead of selecting a less-specific fallback. Reads preserve
  pending edits under `no_autoflush`; freshness follows caller isolation.
  `StrictSettingResolutionError` and `StrictSettingResolutionReason` expose
  bounded declaration diagnostics without values or underlying exception text.
  Existing resolver behavior is retained.

- **Exact conflict-savepoint completion protocol.** The supported
  `transactions` module exports `ConflictSavepointState`,
  `ConflictSavepointPhase`, `ConflictSavepointProtocolError`,
  `current_conflict_savepoint`, `claim_conflict_savepoint_commit` and
  `conflict_savepoint_requires_rollback`. Assemblies can observe exact root,
  child and phase, and consume one claim during Kernel's own release after
  validating their stored root. Observation and participant BODY grant no
  completion permission. Public-export and compatibility declarations cover
  both new surfaces.

### Fixed

- **Context-independent canonical financial values (2026-10-14).** Decimal
  encoding renders the exact coefficient and exponent without `normalize()`;
  Money encoding derives integer minor units without context-sensitive
  arithmetic, including values constructed with clamping. Correct exact `cv1`
  frames retain their bytes. Previously rounded frames change, and values
  previously rejected by ambient traps can now encode. This is an observable
  correction for those callers: persisted identities need the compatibility
  review below, never automatic rehashing or acceptance of a collided digest.
  [Compatibility](COMPATIBILITY.md#canonical-financial-encoding-correction--2026-10-14)
  and the dated source inventory record the limits. This inventory is source
  evidence, not a verified publication.

- Conflict-savepoint recovery requires successful rollback of the exact child
  and restoration of the same active enclosing transaction. Unproven cleanup
  or post-release callback failure latches the exact root and prevents commit,
  even if the original error is caught. Only that root ending clears the
  latch. Cleanup preserves the original exception and cause; Kernel never
  completes the caller's outer transaction.

## 0.1.0a104 — Release inventory

This section inventories the source intended to ship first in `0.1.0a104`.
Its presence is not allocation, publication or tag evidence — see the
`0.1.0a103` section above this one for that distinction stated in full.

### Added

- **Sealed database-runtime binding.** A product can now supply, and
  optionally require, its own `DatabaseRuntime` instead of always resolving
  the reference assembly's. `bind_database_runtime` (idempotent on an
  identical runtime or a strengthened policy; refuses a different runtime or
  a weakened one) and `resolve_database_runtime` (the sole reader) replace
  the free install/get/clear/set-required mutators. Every kernel-owned
  consumer — `deps.get_db`/`get_platform_db`, the tenant middleware's
  resolver session, `app_factory`'s startup checks, `machine_auth` — reads
  through the one sealed binding; no public path clears or downgrades it
  (#677).

- **Typed per-transaction isolation.** `readonly_session()` runs REPEATABLE
  READ with `postgresql_readonly=True`, so a write inside the block is
  refused by PostgreSQL itself (error 25006), not merely by convention.
  `serializable_session()` runs SERIALIZABLE. Both apply their isolation mode
  before the transaction begins — ahead of every `after_begin` listener,
  Sub's tenant-GUC hook among them — closing a gap where SQLAlchemy 2.0.51
  silently discards execution options applied to an already-transacted
  session instead of raising (Kernel slice 3, #681).

- **Declared generated build asset.** Every published wheel has always
  carried a sixteenth static file, `css/main.css` (the compiled Tailwind
  stylesheet), that no tag accounts for: it is gitignored as a build
  artifact and a function of the whole repository's Tailwind input at build
  time, not of the kernel package alone, so two releases with byte-identical
  kernel sources can legitimately ship different CSS. The build now proves
  and refuses rather than silently shipping it: every git-tracked static
  file must survive the build, the generated delta must be exactly
  `{css/main.css}`, and the complete post-build tree must equal the wheel and
  the sdist byte-for-byte in both directions, including symlink/hardlink
  member checks.

### Fixed

- `product_database_catalog`/`database_catalog_comparator` no longer treat a
  physical PostgreSQL column-ordinal gap left behind by a `DROP COLUMN` as
  drift. Ordinal gaps are documented physical semantics of the catalogue now,
  not a false-positive mismatch (#715).

## 0.1.0a103 — Release inventory

This section inventories the source intended to ship first in `0.1.0a103`.
Its presence is not allocation, publication or tag evidence: before a verified
artifact exists, consumers cannot obtain these capabilities from the registry;
after publication, the annotated tag and permanent release-verification record
establish which exact bytes shipped. That distinction prevents this changelog,
which is itself included in the wheel and tag, from becoming false when the
release transition it describes completes.

### Added

- The canonical kernel public-export catalogue is now shipped as
  `dotmac_kernel/public_exports.json`, with all supported and internal modules
  classified and modules without a literal `__all__` represented explicitly as
  unavailable. Source-derived bytes are checked without importing modules, and
  successor `KernelReleaseEvidence.v2` records require and bind the exact
  catalogue size, digest and schema. Existing a101/a102 v1 records remain
  unchanged.

- `dotmac_kernel.namespaces.MIGRATION_OWNER_LEDGER_DIGEST` and its verifier —
  `migration_owner_ledger_digest`, `verify_migration_owner_ledger_digest`,
  `encode_migration_owner`, `encode_migration_owner_ledger`,
  `MIGRATION_OWNER_LEDGER_DIGEST_DOMAIN`, `LedgerDigestError`. A committed
  content digest of the whole allocation ledger, and the thing that makes two
  sibling allocation branches CONFLICT instead of merging into a duplicate.

  The measured defect: two branches off one base, one appending a row at the
  tail and one inserting a row mid-list with the SAME `prefix`, merge under
  `git merge-tree` with exit 0 and produce a ledger holding two rows on one
  prefix. Nothing caught it. The ledger offered nothing to conflict on — an
  order-insensitive tuple, a list `__all__`, a set literal, an unordered table.
  A counter would not fix it: two branches can both change 90 to 91 on identical
  text. The value has to be a function of the ledger's CONTENT, so it is a
  `cv1:` digest over every field of every `MigrationOwner`, rows SORTED BY OWNER
  — sorting is load-bearing, or a branch dodges the conflict by inserting its
  row somewhere else in the tuple.

  Reordering keywords or reflowing the literal is NOT a row change: the gate
  normalises through `ast.unparse` and sorted keywords, because a gate that
  demands a bump for formatting teaches reviewers to bump reflexively. The
  digest forces a human to RESOLVE; it decides nothing about the resolution, so
  `test_the_shipped_ledger_itself_composes` stays and is asserted by name.

  Ledger unchanged: 84 rows. This introduces the digest over TODAY'S ledger and
  allocates nothing — the one-time transition below is why it lands alone.

- The supported submodule `dotmac_kernel.semantic_encoding` — `encode`,
  `encode_fields`, `encode_ordered`, `encode_unordered`, `digest_of`, `ABSENT`,
  `CANONICAL_ALGORITHM`, `CanonicalEncodingError`, `canonical_decimal` and
  `canonical_instant`. One encoder for values that get digested:
  every value goes into a length-prefixed, self-describing frame, so no two
  adjacent field values can reassociate into a different field split; `ABSENT`
  is a TYPED sentinel, so a missing value cannot collide with `""` or the text
  `"None"`; and `digest_of` domain-separates, so one document's digest can never
  coincide with another's. GREENFIELD AFTER INVENTORY, not a product-first
  extraction — `docs/inventories/semantic-encoder-sources.md` audits seven
  repositories at immutable revisions and finds no encoder with all four
  qualifying properties. It sits BESIDE `fingerprint_of`, not instead of it.

### Fixed

- `encode_ordered` no longer treats a caller's `bytes` value as an already-
  encoded frame. That made `encode_ordered(["abc"])` and
  `encode_ordered([b"s3:abc"])` produce identical bytes in the facility whose
  contract is injectivity. Public inputs are now always encoded as values;
  the migration-owner ledger uses a private, explicit frame-composition helper
  and retains its existing `cv1` bytes and committed digest.

- `scripts/check_allocation_serialized.py` checks the ONE-TIME TRANSITION into
  a digested ledger instead of skipping it. It returned early whenever the row
  set was unchanged, before reading either digest — so the legitimate bootstrap,
  a head carrying a MALFORMED digest, and a head carrying NO digest all exited
  0, by the same unvalidated path; and a branch that allocated during the
  transition exited 2, INDETERMINATE, the code a reviewer reads as "the gate is
  broken" rather than "you did the forbidden thing". The transition is now its
  own check and may do exactly one thing: introduce a well-formed digest over an
  unchanged row set. `committed_digest` becomes the nullable `find_digest`,
  because absence means the transition at the merge base and a REMOVAL at head —
  both refused, with distinct diagnostics. Exit 2 is kept for what the gate
  genuinely cannot read, such as a digest built by an expression.
  `tests/architecture/test_allocation_gate_cli.py` asserts exit status and
  diagnostic through the real subprocess, with its own non-vacuity note.

## 0.1.0a102 — 2026-09-05

Published and tagged `dotmac-kernel-v0.1.0a102`, peeled to
`7a3c128b06eaba09784a9d8409d036169b3caa68`. Registry bytes were verified equal
to the retained build bytes for both the wheel and the sdist, and the permanent
record is `docs/inventories/kernel-release-verifications/0.1.0a102.json`.

This section lists ONLY what that tag carries. The ledger-digest entries above
were written against this heading while it still read `Unreleased`, and moving
them was not optional: `tests/architecture/test_kernel_changelog_release_claims.py`
refuses a tagged heading that names a module its tag does not hold, and it
named `semantic_encoding` here.

### Added

- `dotmac_kernel.request_evidence` — one owner for the per-request evidence
  context: who a request appears to be, from where it arrived, and under what
  correlation it is logged. Extracted product-first from `dotmac_erp`'s
  `app/net.py` and `app/observability.py` at commit
  `e286636baea382e3978e779acd3155cea27e82b8`, with ERP's own parity suites
  recorded in `EXTRACTION.toml` and carried across.

  Ported behaviour, including both ERP repairs that are part of it. A bare
  proxy entry derives its prefix from the ADDRESS FAMILY — neither `32` nor
  `128` appears in the parser, because ERP appended `/32` regardless of family
  and a bare `::1` parsed cleanly into `::/32`, silently trusting 7.9e28
  addresses. An explicit prefix survives as written, so `2001:db8::/32` is
  honoured and a "refuse every IPv6 entry" fix is refused as a near miss. An
  entry that carries characters and does not parse REFUSES at construction:
  dropping it fails closed for forwarded-header trust but silently for
  deployment correctness, and it destroys client provenance for every consumer
  that reads the client address.

  Two ERP behaviours are deliberately NOT ported. The trusted set is TYPED
  CONFIGURATION a product constructs and hands in, never an import-time
  `os.getenv` read — an architecture test asserts by AST that the module never
  reaches the environment. And the actor arrives through a product-supplied
  resolver or `bind_actor`, never a JWT decoded inside the middleware, because
  the kernel has one authentication seam and does not grow a second.

  Every field is written on every request, anonymity included and explicit;
  every `set()` token is reset in `finally`. ERP's creator wrote the actor only
  `if actor_id:` and reset nothing, so an anonymous request inherited whoever
  was authenticated on that worker before it — a live cross-request identity
  leak. `RequestActor` carries kind, id and scopes as three independent facts:
  the kind is declared, never recovered by splitting an identifier, and scopes
  are evidence that this module gives no authorization meaning.

  Pure ASGI, and that is correctness rather than style: `BaseHTTPMiddleware`
  runs each request in its own task and hands a concurrency proof an isolation
  it did not earn. The same is true of `asyncio` tasks generally, so the test
  suite asserts that its own task-based concurrency proof passes against a
  planted broken creator, and carries two proofs that CAN fail — a sequential
  anonymous-after-authenticated leak and a nested overlap inside one context.

  NOT DECLARED, deliberately: no `request_evidence_context` profile binding, no
  provider entry point, and nothing in `SUPPORTED_MODULES`. A binding whose only
  consumer is a test is absent. Nothing composes this today.

  ONE OPEN SEAM, recorded rather than closed:
  `dotmac_kernel.middleware.observability.ObservabilityMiddleware` also writes
  `dotmac_kernel.logging.request_id_var`, which this facility bridges to so log
  lines keep a correlation id. The two are ALTERNATIVES, not layers; an assembly
  must install one. No guard catches installing both, and none is claimed.

## 0.1.0a101 — 2026-09-03

Published and tagged `dotmac-kernel-v0.1.0a101`, peeled to
`037ef065376c0ad4597cc59f86f4ef3eb7d5322b`.

This heading said `Unreleased` for the whole of a101's published life, and while
it did, the request-evidence entry above was filed beneath it. The changelog
therefore credited a101 with a module its tag tree never held and its wheel does
not contain — source-complete read as installable, which is the defect this
repair exists to stop repeating. The entry now sits under the version that will
actually ship it, and
`tests/architecture/test_kernel_changelog_release_claims.py` refuses any section
whose heading is already tagged and which names a `dotmac_kernel` module that
tag does not carry.

### Fixed

- Keep `dotmac_kernel.app_factory.create_app` importable from both its direct
  module and the package-root public surface before a product installs its
  database driver or supplies database URLs. Tenant middleware now resolves
  the assembly-owned `resolver_session` lazily when a request actually needs
  tenant resolution instead of importing `dotmac_kernel.db` while the
  application factory is imported. A clean-wheel subprocess gate exercises
  both public import forms with `DATABASE_URL`, `PLATFORM_DATABASE_URL` and
  `PYTHONPATH` absent, refuses if `dotmac_kernel.db` or `psycopg` entered the
  process, and carries a planted eager-import sensitivity case. `psycopg`
  remains a product/deployment dependency rather than kernel metadata.

## 0.1.0a100 — 2026-08-31

The version is the numeric successor of the immutable a99 tag. It becomes an
allocated release only through `KernelReleaseAuthorization.v1`; this heading
records the already-landed contents before the authorization binds their exact
bytes.

### Added

- `dotmac_kernel.product_database_catalog` — a separate, canonical build-once
  database-structure attestation for an exact product release. Module
  contributions reference the table identities already owned by
  `ModuleManifest`; schema, declaration owner and persistence plane are derived
  during composition rather than authored twice. The immutable snapshot binds
  PostgreSQL major, exact schema extent, lineage heads, relation kinds, ordered
  columns, structured PostgreSQL type identity and modifiers, nullability,
  default/identity/generated state, and collation. Parsing refuses unknown or
  non-canonical bytes, duplicate JSON keys, incomplete stateful modules,
  duplicate relations, ambiguous plane selection, and host fragments
  impersonating module owners. `ProductManifestSnapshot` v1 is unchanged.
- `dotmac_kernel.api_documentation` — who may read an assembly's API
  documentation, DECLARED per assembly rather than inherited from FastAPI.
  `create_app` built `FastAPI(title=..., lifespan=...)` and passed none of the
  four suppression arguments, so every assembly over this kernel served a
  complete, unauthenticated description of its own API — including deployments
  whose ingress proxies `/` wholesale.
  - **`ProductAssemblySpec.api_documentation` is REQUIRED**; `create_app`
    refuses to build without it. A kernel default would be an exposure nobody
    declared, chosen by the party with the least information about where the
    deployment sits — which is the inherited behaviour being repaired.
  - **Suppressed at construction, not repaired afterwards.** Extracted
    product-first from `vendor_cp.api_documentation`
    (`dotmac_platform_control_plane` PR #94, head `cbc433cf`), which had to
    delete routes and clear attributes after the factory returned because it did
    not own the constructor. The kernel does, so the route surgery is dropped: a
    route that is never mounted cannot be missed by a later filter, re-added by
    a subsequent `include_router`, or depend on the order two post-hoc steps run
    in. The audit half is kept verbatim, because it asks a different question —
    the arguments are what the assembly meant, `audit_api_documentation` reads
    what it serves.
  - **Two planes, never mixed.** `PLATFORM_BEARER` is expressible only for the
    DOCUMENT plane: a browser navigating to `/docs` sends no `Authorization`
    header, so the only way to make a bearer-gated page "work" is a session
    cookie — the cookie/bearer confusion this prevents. No documentation route
    may carry a cookie-transport guard under any exposure.
  - **Resolution fails closed.** Only the enumerated development and test
    spellings publish; UNSET, blank, a typo and `staging` all resolve to
    `production`, which mounts no browser pages and serves the OpenAPI document
    only behind `require_platform_admin`. Deliberately stricter than
    `Settings.environment` (defaults to development) and `Settings.is_production`
    (treats `staging` as non-production): a developer who must type
    `ENVIRONMENT=development` has lost a minute, a host that forgot the line has
    published its whole API.

- `dotmac_kernel.facet_principal` — the principal a browser facet ALREADY
  authenticated, projected so a module-owned surface can attribute an action
  without authenticating a second time. `FacetPrincipal` carries the facet, the
  `BrowserSecurityPlane` it was established on, the subject id, the subject as
  the assembly's provider returned it, and the tenant on the tenant plane;
  `require_facet_principal(request, plane=...)` refuses, and
  `facet_principal(request)` is the optional read for a surface that renders
  differently for an anonymous visitor.
  - **It is a projection, not an authenticator.** The composed surface
    dependency already resolves the principal — the tenant path spent it on
    admission and let it fall out of scope, and the non-tenant path bound it to
    `_principal` purely to force the dependency to run. So the actor was
    reachable only by re-reading the cookie, and a second credential read is a
    second authentication owner wearing a helper's name: it can disagree with
    the facet about who is acting, and it multiplies where a token fix must
    land. Six Wave 2 module surfaces each inventing their own is the
    parallel-authority shape ADR-0024 exists to remove.
  - **Absent refuses; it never authenticates a fallback.** There is no
    credential-reading code path in the module at all, asserted structurally by
    a source scan (with its own positive-sample sensitivity proof) rather than
    behaviourally, because no behavioural test can show the absence of a path it
    did not happen to trigger. It imports no authenticator and no database
    session.
  - **The wrong security plane refuses, in both directions.** The caller
    DECLARES the plane it is written for; the guard never infers it from the
    principal, which would make it agree with whatever it was handed. A
    tenant-plane identity reaching a platform surface fails loudly rather than
    being attributed, and the matching-plane positive control is asserted beside
    each refusal so the guard cannot pass by failing everything.
  - The public (`none`) plane can neither be recorded nor required, and a
    tenant-plane principal with no tenant is refused at construction.

### Release integrity

- `KernelReleaseAuthorization.v1` binds the protected-main base, previous
  annotated tag, next numeric alpha and normalized release-input digest before
  a version can lose its `+dev` marker. The authorization-only commit and its
  immediate allocation child are verified again at build, publish, registry
  read-back and tag creation, then consumed by the automatic release record.
- The post-tag recorder deterministically refreshes the released-source census,
  so a new kernel tag cannot leave protected main red on a stale count.

## 0.1.0a99 — 2026-08-26

### Changelog correction — credential lifecycle bytes already in a99

The immutable a99 artifact contains `dotmac_kernel.credential_lifecycle`, but
its release heading omitted the following notes and left them under
`Unreleased`. This correction changes no artifact and allocates nothing; it
records what the existing a99 bytes already contain.

- `dotmac_kernel.credential_lifecycle` — the single owner of HUMAN password
  credential decisions: provisioning, verification, individually authorized
  reset completion, and approved cohort force reset. Stateless and
  storage-neutral: no ORM, no web framework, no provider client, no network
  import, and every database effect through a typed product port inside the
  CALLER's transaction.
  - **Provisioning cannot accept password material.** `provision` has no
    parameter a secret could arrive through and no return value one could leave
    through. It generates material from an injectable cryptographic source,
    hashes it with the kernel's canonical primitive, sets reset-required, and
    emits a durable RECOVERY INTENT — the subject reaches a usable credential
    through the product's own proven recovery channel, never through a returned
    or delivered value. Product-first evidence: `dotmac_sub`'s
    `reseller_onboarding._create_credential` took a caller-supplied `password`
    that no supported caller ever passed, and that unused parameter is how one
    value reached 24 external organisations (removed in Sub PR #2826). Removal
    is absence; this signature makes the shape unrepresentable.
  - **Verification returns a typed verdict, never a boolean** — `accepted`,
    `reset_required`, `invalid`, `locked`, `disabled`. `dotmac_sub` has FOUR
    verification owners across four files, each re-deriving active, locked and
    reset-required for itself; a boolean cannot carry the answer, which is why
    they disagree. The engine NEVER issues a session: HTTP mapping and session
    issuance stay with the product adapter.
  - `CredentialResetPlanV1` / `CredentialResetAuthorizationV1` /
    `CredentialResetReceiptV1` with `CredentialResetPlanDigestV1`, a TYPED
    digest owned by this module — not a universal kernel digest and not
    `dotmac-deployment-control`'s. Plans sort their targets canonically, refuse
    empty, duplicate, malformed, stale and changed cohorts, and are applied all
    targets or none. Authorization is a separate record and deliberately carries
    no `approved_by`: `approval_decision_ref` points at the product's own
    approval record, which owns the actor. Idempotency is checked BEFORE
    expiry, because returning a stored receipt performs no effect: a false
    "expired" on work that already happened is how an operator comes to reset a
    cohort a second time.
  - Ports: `CredentialStorePort`, `SessionRevocationPort`, `RecoveryIntentPort`,
    `PasswordPolicyPort`, `CredentialAuditPort`. Principal kinds, applications,
    credentials, reason codes and approval decisions are OPAQUE strings the
    engine never parses or branches on.

### Credential-lifecycle safety and compatibility

- **NEW behaviour, not extracted behaviour:** `password_needs_rehash` returns
  zero hits across `dotmac_sub`, `dotmac_erp` and
  `dotmac_vendor_control_plane`. `CredentialVerificationResult.replacement_hash`
  — the legacy-hash upgrade requested after a successful verification — is built
  and tested here for the first time. Calling it ported would be a false
  product-first claim.
- Lifecycle state is disclosed only AFTER the password matches, and a missing
  credential costs the same work as a live one, so neither the verdict nor the
  timing is an account-existence oracle. This is a deliberate departure from the
  audited products.
- The kernel ships NO password policy. A default here would quietly become every
  product's policy.
- Nothing is deprecated, moved or removed. `dotmac_kernel.security` keeps its
  primitives unchanged; the facility is an owner above them, and no existing
  caller is affected.
- Not adopted by any product. `dotmac_sub` is the named first adopter and its
  cutover has not started; the retirement gate is in
  `docs/inventories/credential-lifecycle-sources.md`.

### Added

- `dotmac_kernel.permission_provisioning` — a pure, storage-neutral planner
  that separates module-owned permission definitions from assembly-owned role
  definitions and versioned role-grant profiles. Its normalized,
  schema-versioned digest supports migration previews and drift evidence.
- `ProductAssemblySpec.role_definitions` and `role_grant_profiles`; `create_app`
  compiles their read-only plan into `app.state.permission_plan` and uses the
  same declaration set for mounted-route validation.

### Safety and compatibility

- Stage 1 produces additive permission, explicitly authorized role, and grant
  inserts only. It preserves unknown/operator state and existing descriptions,
  refuses inactive desired state and implicit role creation, and performs no
  startup persistence writes.
- Request authorization continues to evaluate `PermissionSpec.default_roles`.
  Products retire that compatibility path only after persisting an assembly
  profile and proving decision parity.

## 0.1.0a98 — 2026-08-26

One release, four independent changes: the public engine-free transaction
and fingerprint surface, a facet-admission security repair, the instantiable
database runtime, and the owner-attested capability artifact grammar. None
depends on the others; they ship together because none had been published
separately.

### Added

- `dotmac_kernel.transactions` — the public engine-free
  `conflict_savepoint` surface for services that receive an application's
  caller-owned session. It does not import settings, construct an engine, or
  own the outer commit/rollback; `dotmac_kernel.db` retains its compatibility
  re-export for reference-assembly callers.
- `dotmac_kernel.session_runtime` — the engine/session/tenant-context runtime
  as an INSTANTIABLE `DatabaseRuntime`, so a product supplies its own
  deployment configuration, credentials and tenant identity instead of
  reimplementing the boundary. Build once means the implementation is written
  once and instantiated per product, not that every application shares one
  running database.
- `DatabaseRuntime.tenant_scope(session, tenant_id)` — scope a CALLER-OWNED
  session for the duration of a block. Ported from `dotmac_erp`'s production
  `tenant_scope_for_session` (hard rule 22, product-first extraction): a
  transaction-local prime plus an `after_begin` listener that re-arms every
  later transaction. This is the seam for a product that owns its session
  lifecycle and wants the kernel's scope discipline without its session
  factory.
- `DatabaseRuntime(legacy_tenant_settings=...)` — additional Postgres settings
  primed alongside `app.current_tenant`, in the same statement and with the
  same value, for tables not yet on a composed module lineage. A shrink-only
  transitional set, exposed as a property so an adopting product can ratchet it
  to zero in its own architecture test. The canonical setting name itself is
  NOT configurable: every module lineage's RLS policy reads
  `public.app_current_tenant_id()`, so it is a cross-repository contract rather
  than a deployment knob.
- `dotmac_kernel.db.runtime` — the reference assembly's instance, public so a
  consumer sharing this module's configuration need not re-derive engines from
  the same environment.
- `dotmac_kernel.capability_contract` — `CapabilityContractSnapshot` (a
  product owner's capability: identity, operations, configuration fields,
  endpoint requirements and activation checks) and `CapabilitySchemaDocument`
  (held canonical JSON Schema bytes). Both are exact documents rather than
  descriptions of one: canonical JSON is re-serialized and compared on parse,
  so bytes that are valid JSON but not THE canonical document are refused
  rather than normalized; nested declarations must already be canonically
  ordered and unique, so a digest can never attest one spelling while callers
  reason about another. `capability_code` is unversioned and the public
  `capability_id` is derived, so a version can never disagree with itself.
  Configuration values carry `reference` and `secret_reference` as distinct
  types and the document dereferences neither — it is value-free by
  construction (ADR-0009).
- `dotmac_kernel.capability_composition` — `CapabilityCompositionSnapshot` and
  `CapabilityEvidenceBinding`: APPLY-output to APPLY-input evidence edges. Each
  binding pins both capability identities AND both schema ref and digest,
  requires the source path be classified `public_non_secret`, proves source and
  target `type`/`format` agree, and carries an explicit per-edge coverage axis
  so completeness is owner-signed rather than caller-assumed.
- One repair to the ported grammar, recorded rather than folded in silently:
  `CapabilityCompositionSnapshot.require_compatible_with` resolved the source
  capability's APPLY-INPUT schema unconditionally and then handed it to a
  selector check that no-ops when no selector is declared, so every caller had
  to hold a document the proof never read. It is now resolved only when a
  selector consults it, and a selector binding with that schema withheld is
  still refused, so laziness cannot turn a missing document into a skipped
  check (ADR-0068 § 8).
- Schema documents permit only LOCAL `$ref`/`$dynamicRef`/`$recursiveRef` and
  require draft 2020-12. Validation can therefore never become a network read —
  the property the release lane also enforces from the outside.

### Changed

- `tenant_session` and `tenant_session_by_slug` now scope through
  `tenant_scope` instead of a session-level setting plus a reset-and-commit
  `finally`. Same observable contract, one fewer hazard: nothing outlives a
  transaction, so no scope can ride a pooled connection out to the next
  borrower, and there is no reset left that a dying process can skip.
- `dotmac_kernel.db` is now one instance of `DatabaseRuntime` rather than the
  implementation itself. Every public name is unchanged, still module-level and
  still bound once, so dependency identity and existing monkeypatch seams hold.
  It remains EAGER on purpose — importing it still requires a parseable
  `DATABASE_URL`, which is what keeps the package-root import guards honest.

### Fixed

- `dotmac_kernel.fingerprints` is now registered in `SUPPORTED_MODULES`,
  reconciling the machine-readable public surface with the compatibility
  contract published when the persistence-free module was introduced in a88.
  A fresh-process canary proves it imports without loading the kernel database
  runtime or the persistence-backed idempotency ledger.
- `WebSurfaceRegistry` now REFUSES a facet that declares an
  `admission_permission` while its authentication profile enters the
  `platform` or `none` security plane. Admission is evaluated as
  `authorize_party(db, tenant, party, code)`, which requires a tenant-scoped
  `Party`: a platform profile resolves a `PlatformAdmin` and a public profile
  resolves no principal at all, so the runtime's non-tenant context dependency
  never consulted the permission. The binding was therefore invalid, and its
  failure mode was silent admission — a reviewer saw the permission on the
  facet, the catalogue confirmed it was declared, and every request was let
  through. Startup now fails instead. The existing declared-permission check is
  unchanged, a platform facet WITHOUT admission stays valid, and no
  `UI_CONTRACT_VERSION` bump is required: this rejects a composition that could
  never have been enforced, so no valid assembly's contract changes.

### Notes on the capability artifact grammar

- **No new dependency.** Both modules are stdlib plus
  `dotmac_kernel.product_manifest`; neither imports `jsonschema`, an ORM, or a
  web framework, so `import dotmac_kernel` stays database-free.
- **Product-first (hard rule 22).** `ProductManifestSnapshot` is the qualifying
  canonical-document convention already in the kernel, and Sub's assembly is
  the qualifying owner of real capability declarations. The checked-in
  inventory records that no product held the richer typed capability-contract
  document to extract, so its generic shape is greenfield AFTER inventory
  rather than a fork of a running implementation. Source of record:
  `docs/inventories/provider-capability-sources.md`.
- **The kernel owns the DOCUMENT, not the lifecycle.**
  `dotmac_integration.capability_registry` keeps the runtime registry, schema
  grace and deprecation succession; nothing in this release duplicates them,
  and nothing in it is installed at runtime. ADR-0068 records the boundary and
  the two questions Integration must answer when it adopts.

## 0.1.0a97 — 2026-08-25

### Added

- The versioned `WebFacetMount` / `WebSurfaceContribution` browser-composition
  contract, with assembly-bound authentication profiles, admission permissions,
  named-route navigation, exact UI compatibility, namespaced package data and
  browser-capability validation.
- Request-scoped `SurfaceContext` and a single mounting runtime that qualifies
  route names, filters tenant navigation through the same permission and
  entitlement decisions as routes, resolves facet shell/login/landing/logout
  references, confines post-login redirects to the active facet, and preserves
  contract-v1 `web_routers` / `nav` through a bounded
  adapter.
- Signed, expiring and browser-session-bound CSRF tokens with both header and
  hidden-form transports. Cookie-browser CSRF is now an explicit route
  dependency rather than a URL-prefix or "some cookie exists" heuristic.
- Closed `BrowserSecurityRequirement` declarations on browser-capability
  providers and deterministic CSP composition from requirements used by
  enabled surfaces only.

### Changed

- The module contract advances to generation 2; generation 1 remains supported
  for the legacy browser declaration during migration. An omitted version now
  infers generation 1 when legacy `web_routers`/`nav` are present, while v2 and
  headless declarations infer the current generation; explicit versions remain
  authoritative.
- Legacy browser declarations require an assembly-declared `staff_admin` facet
  with both authentication and admission permission. The compatibility adapter
  no longer synthesizes an unsecured fallback. The kernel's pre-existing,
  already-secured platform UI retains a bounded compatibility facet when an
  assembly has not yet declared `platform_admin`; an explicit facet takes
  precedence.
- A disabled dashboard feature no longer leaves the staff facet pointing at its
  absent landing route; `DISABLED_FEATURES=web` drops the dashboard without
  failing application construction.
- Template security and full-page/fragment governance now derive their roots
  from the composed assembly and v2 surface packages instead of a fixed list of
  admin-directory globs.
- Shared staff/platform shells add skip links and main landmarks; the staff
  mobile drawer now renders a visible sidebar, exposes its expanded state,
  traps/restores focus and supports Escape/backdrop dismissal instead of
  inheriting the desktop-only hidden class. Platform header groups wrap on
  narrow screens.
- `require_web_party` owns cookie authentication only. Broad portal entry is a
  declared facet permission and granular operations remain module route guards;
  `require_web_auth` is retained as the generation-1 party/roles adapter.

### Security

- Pre-auth unsafe browser operations, including login, now require CSRF proof
  even when the request carries no cookies. Production requires a dedicated
  `CSRF_SECRET` of at least 32 bytes, refuses `CSRF_ENABLED=false`, and emits a Secure
  expiring `__Host-csrf_token` cookie. Explicit cross-site Origin/Referer and
  Fetch Metadata are rejected as defence in depth.
- The vendored Alpine CSP build no longer receives the stale `'unsafe-eval'`
  grant; inline error-page event handlers moved into the self-hosted JS bundle.
  A raw CSP override cannot discard active typed capability requirements.
- Browser platform logout now revokes its server-side `PlatformSession` before
  clearing the assembly-declared cookie.
- `require_csrf` now treats missing `CSRFMiddleware` state as a configuration
  error instead of silently disabling validation. The composed-route
  architecture canary also fails if it scans zero unsafe browser routes.
- Raw CSP compatibility values must retain every computed baseline directive
  and may only remove sources even when no typed browser requirement is active;
  partial policies, new directives and widened sources fail application
  construction.

## 0.1.0a96 — 2026-08-25 — UNRELEASED / SKIPPED

> Release oracle: protected `release_run` `32931542586` succeeded for
> `0.1.0a97` from commit `548084fd74779ccf1ad436e1201e03cb9239631a`, and
> `dotmac-kernel-v0.1.0a97^{commit}` peels to that exact commit. As of that
> verification, the tag history skipped `0.1.0a96`; the kernel release captain
> owns refreshing this observation if release history changes. `0.1.0a96` is
> permanently retired and must not be backfilled. The changes recorded below
> first became installable in `0.1.0a97`.

**A machine credential now says WHOSE it is, and rotates without dropping a
call.** Continues the a90 machine-credential facility (`0027_machine_credential`)
rather than replacing it: `machine_auth` keeps its one-SELECT contract, its
dedicated held key, its no-fallback hashing and its exact scopes.

Migration `0028_machine_attribution` (kernel lineage, revises
`0027_machine_credential`).

### Added

- `dotmac_kernel.source_applications` — which APPLICATION issued a command,
  presented a credential, or caused an audit row. An open registered string per
  ADR-0008, never an enum, so a deployment names its peers without a kernel
  change. Two separate installed facts, deliberately not conflated: the
  ACCEPTED-peer registry (`install_source_applications`) and this process's own
  HOST identity (`install_host_application`). Membership is exact — no prefix,
  no substring, no wildcard entry.
- `machine_credentials.source_application`, and `MachinePrincipal.application`.
  Neither source product records this: Sub identifies its CRM caller by the
  presence of an `integration:crm` scope, so identity is a side effect of
  authorization and two keys holding that scope are permanently
  indistinguishable in the trail.
- `audit_events.source_application`, resolved by `write_audit_event` from an
  explicit caller-supplied value or from the host identity, and REFUSED when
  neither exists. No `"system"`, no `"unknown"`, no NULL going forward.
- `CommandEnvelope.source_application`, required. An unattributed command
  raises at construction; `process_once` additionally refuses an issuer this
  deployment does not declare, before the idempotency ledger is touched.
- `dotmac_kernel.machine_rotation` — `issue_credential`, `begin_rotation`,
  `complete_rotation`, `cancel_rotation`, `revoke_credential`. The write side,
  kept out of `machine_auth` so that module still contains nothing that writes.
- `SOURCE_APPLICATION` and `ACCEPTED_SOURCE_APPLICATIONS` settings, installed by
  `create_app`. `SOURCE_APPLICATION` empty means "derive from the assembly
  spec's name"; when nothing usable can be derived, NO host identity is
  installed and anything this process originates fails loudly at the audit write
  instead of recording a guess.

### Changed

- A rotation is a WINDOW, not an overwrite. `next_key_hash` holds the incoming
  digest; both digests authenticate to the SAME principal with the same scopes
  and attribution until an explicit `complete_rotation`. Nothing retires the
  outgoing secret on a timer — `rotation_started_at` is an operational report
  and is deliberately not an input to any authentication decision. Sub's
  `rotate_api_key` overwrites `key_hash` in place and its own docstring says the
  old secret stops working immediately, which for an unattended machine caller
  is an outage.
- A credential whose `source_application` is NULL no longer authenticates, with
  the same opaque message every other refusal uses. The column is nullable for
  exactly one release so an existing deployment can attribute its rows; open at
  rest is not open at runtime.

### Inventory correction

The merged inventory recorded Sub as scope-EXACT, on the strength of
`_api_key_principal`'s docstring ("access is exactly its `scopes`"). The
ENFORCEMENT disagrees with that docstring: `has_permission` expands the required
permission through `_wildcard_ancestors` (`network:nas:write` becomes
`["*", "network:*", "network:nas:*"]`) and matches the key's scopes against the
expansion, so a key holding `network:*` invokes every capability in the domain
and a key holding `*` invokes all of them; `_permission_domain_aliases`
additionally rewrites `customer:` to `subscriber:` and back. Sub is a
wildcard-and-alias implementation whose comment says otherwise, which is worse
than one that says so plainly. `docs/inventories/machine-credential-sources.md`
carries the dated amendment.

### Adopter note

`dotmac_sub` transcribed `machine_credentials` into its own migration `551`
(`docs/inventories/sub-lineage-dispositions.md`, amendment 2026-08-24), so this
revision's columns are a follow-up there before it can pin this kernel.

This release composes or adopts no module and performs no product writer
cutover. Publication, install-back verification and tagging remain the dedicated
kernel release workflow's responsibility.

## 0.1.0a95 — 2026-08-24

**Allocate the `response_obligations` database identity.** This additive
release adds one row to `MIGRATION_OWNER_LEDGER` so a shared response-time
clock can own a namespace. It changes no behaviour for any existing consumer.

### Added

- `RESPONSE_OBLIGATIONS_MIGRATION_OWNER` — owner `response_obligations`,
  prefix `ro`, branch label `response_obligations`, schema `mod_sla` — and its
  entry in `MIGRATION_OWNER_LEDGER` and the public `__all__`.

The allocation exists because response-time promises are not one domain's
property: Sub already carries an `entity_type` on both its SLA policy and its
SLA clock, ERP recomputes the same targets at read time, and CRM keeps a third
copy. `dotmac-durable-timers` schedules the sweeps and
`dotmac-operational-escalations` decides the consequence; the clock itself had
no owner until now.

## 0.1.0a94 — 2026-08-23

**Declare product-owned recurring-commerce vocabularies without closing
them.** This additive release gives Subscriptions the same manifest-owned
extension shape already used for capabilities, permissions, flags, audit
actions, outbox routing, settings domains and fulfillment participants.

### Added

- Optional `charge_models` and `obligation_sources` declarations on both
  `FeatureManifest` and `ModuleManifest`.
- Tuple normalization and complete `FeatureManifest` → `ModuleManifest`
  adaptation for both fields, preserving frozen-manifest semantics.

The kernel carries declarations only. It owns no charge-model or obligation-
source member and introduces no enum or database constraint. The checked-in
`dotmac-subscriptions` candidate is the real consumer: its
`SubscriptionVocabularyRegistry` rejects duplicate ownership and its offer,
contract and recurrence commands fail before writing when a code is undeclared.
The fields are optional, so the module contract generation remains V1 and every
existing manifest continues to load unchanged.

This release composes or adopts no module and performs no product writer
cutover. Publication, install-back verification and tagging remain the dedicated
kernel release workflow's responsibility.

## 0.1.0a93 — 2026-08-23

**Allocate the two Cloud service-lifecycle lineages.** Allocation-only: this
adds two rows to `MIGRATION_OWNER_LEDGER` and installs no behaviour. No module
package, no migration, no kernel function.

### Added — `domains` and `hosting` lineages

| Owner | Schema | Prefix | Branch label |
|---|---|---|---|
| `domains` | `mod_domains` | `dn` | `domains` |
| `hosting` | `mod_hosting` | `hs` | `hosting` |

`domains` does **not** get `do`. Its candidate tree carries `prefix="do"` from
before `documents` was allocated, and `documents` holds `do` permanently — an
allocation is never reused or repointed, so the candidate's provisional claim
is invalid rather than merely inconvenient. Landing the row now settles it
while both modules are unreleased and a rename is still free; after data
exists, a moved schema is a data-loss event, not a rename.

`scripts/check_allocation_serialized.py` requires exactly this shape: a branch
that allocates a lineage AND lands its module source fails, because at its own
merge base the row does not yet exist. So the rows land here, alone, where a
duplicate is a visible conflict in one file.

Neither module is on `main` at the time of this release — both survive only on
`salvage/cloud-domains-hosting`. This release makes their prefixes real for the
whole fleet and claims nothing about either module being implemented,
reviewed, tested, published or adopted. a93 is their kernel floor: no published
a85..a92 artifact carries either row.

Authorized by ADR-0030's 2026-08-23 amendment.

## 0.1.0a92 — 2026-08-23

**A binding may name a long host revision.** `PrerequisiteBinding` validated
`provider_revision` against a 32-character bound. That bound belongs to a
different rule, and applying it here refused bindings a host can satisfy.

### Fixed — `provider_revision` no longer carries the module-id cap

`namespaces.MAX_REVISION_ID_LENGTH` caps a MODULE's own revision ids at 32
because a module must install into *anyone's* assembly, including one using
Alembic's default `alembic_version` — `alembic/ddl/impl.py` declares
`Column("version_num", String(32))`, so a module overrunning it is
uninstallable rather than merely untidy. **That rule is unchanged**, and a test
now pins it so this fix cannot be widened into it later.

`provider_revision` is a different thing: it names the HOST assembly's own
revision, in the HOST's own `alembic_version` table, whose width the host
controls. `_REVISION_RE` now bounds it at 255 rather than 32; shape is
unchanged.

Found composing `dotmac-service-orders` into Dotmac Sub. Sub creates
`version_num` as `VARCHAR(255)` and ALTERs pre-existing tables to match, and
carries dozens of ids over 32 characters (longest 44). The two revisions Sub
wrote specifically to supply module prerequisites are 37 and 38 characters, so
the cap made the correct binding unexpressible — and the workarounds available
to an adopter were all worse: rewrite applied migration history, or bind to some
shorter revision that does not actually supply the effect.

This is a pure loosening. No previously valid binding becomes invalid, and no
consumer needs to change anything.

## 0.1.0a91 — 2026-08-22

**Fourteen lineage allocations, no behaviour.** This release adds rows to
`MIGRATION_OWNER_LEDGER` and changes nothing else: no new module, no new
function, no migration of the kernel's own. A consumer on a90 that installs
none of these fourteen modules sees no difference.

### Added — the ADR-0058 ISP essential-domain cohort

`customers`/`cu`, `service_catalog`/`sc`, `qualification`/`qu`, `services`/`se`,
`usage`/`us`, `usage_rating`/`ur`, `service_access_policy`/`sap`,
`inbox_operations`/`io`, `workforce`/`wf`, `fx_policy`/`fx`.

These ten were authored against an "a85" that only ever existed on their own
branch. Every PUBLISHED a85..a90 artifact carries none of them, so that a85 was
never an installable floor — a module pinned to it would have named a version no
resolver can satisfy while every in-tree gate stayed green. a91 is the first
kernel carrying the rows and is therefore their floor.

`services` takes `se` because Surveys holds `sv`. `service_access_policy` takes
the `sap` settled by the three-way `sa` arbitration on `main` rather than the
`sa` its own branch had claimed while unable to see Sales — the branch was green
for exactly the reason that arbitration exists: no check a branch runs on itself
can see a sibling branch's allocations.

### Added — the customer-journey owners

`service_orders`/`so`, `payments`/`pm`, `service_changes`/`sch`,
`operational_escalations`/`oe`.

Four owners the 2026-08-22 audit of `dotmac_sub` PR #2624 found to have
substantive durable state in Sub and no owner in this ledger. Each is
deliberately narrower than the journey it closes:

- `service_orders` owns the service-delivery order and its activation-readiness
  decision. `orders` (commercial), `fulfillment` (saga mechanics), `work_orders`
  (field execution) and `services` (realized lifecycle) keep their own rows.
- `payments` owns payment intent and confirmation correlation. `billing` keeps
  receivables and settlement allocation, `banking` keeps accounts,
  `integration` keeps provider transport.
- `service_changes` owns the durable plan-change/relocation/vacation request,
  its evidence and its checkpoints across the owners it crosses.
- `operational_escalations` owns versioned escalation policy, instances,
  acknowledgement and cancellation. `durable_timers` provides scheduling;
  Messaging/Integrator performs delivery.

`sch` rather than a second two-letter `sc`-alike: `sc` is Service Catalog and
`so` is Service Orders, and three neighbouring service concepts sharing a
mnemonic shape is precisely what the `sa` arbitration says a permanent database
identity must not carry. `pm` rather than `pa`/`pb`/`py`, already Party,
Payables and Payroll.

### Allocation is not adoption

None of the fourteen is published, composed by this assembly, or authoritative
because of this release. `NamespaceRegistry` can now register them; nothing
else changed.

## 0.1.0a90 — 2026-08-22

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `4999bc49` by release run
`32579832544`. Publication makes the machine-credential facility
installable; it composes or adopts no module.

**Machine credentials** — an `X-Api-Key` principal that is not a person.
Extracted product-first from `dotmac_sub` and `dotmac_erp`
(`docs/inventories/machine-credential-sources.md`), which both authenticate
machines with this header and **disagree about what a credential means**.

### Added

- `dotmac_kernel.machine_auth` — `MachinePrincipal`, `authenticate_machine`,
  `require_machine_scope`, `hash_machine_key`, `API_KEY_HEADER`,
  `MACHINE_KEY_SECRET_NAME`, `MachineKeyUnavailableError`.
- `dotmac_kernel.machine_models.MachineCredential` and migration
  `0027_machine_credentials`: `tenant_id NOT NULL`, composite uniques, RLS
  ENABLEd *and* FORCEd with an isolation policy, and the online grants — hard
  rule 11 in one migration.

### The behaviour this facility refuses, and why

Each refusal is a defect in at least one source, not a preference:

- **Empty scopes authorize NOTHING.** ERP's `has_scope` returns `True` for every
  scope when the list is empty — its own docstring calls that the grandfathered
  default. Sub does the opposite. A credential created or migrated without
  scopes is inert in one product and omnipotent in the other, which is the
  single strongest argument for one owner. `scopes` is `NOT NULL` with no
  default, so the row cannot exist without an answer.
- **No unsalted-SHA-256 fallback.** Sub hashes with HMAC when a secret is
  configured and plain SHA-256 when it is not, then accepts either form. The
  comment says production always has the key — but the fallback is a property of
  the CODE, not the environment. Here a missing key raises
  `MachineKeyUnavailableError`: a deployment fault reported as one, not as an
  invalid credential.
- **A dedicated held key.** Sub derives its HMAC subkey from the
  connector-credential encryption key, so rotating one invalidates the other.
  This reads its own secret by name (ADR-0009: held at boot, never dereferenced
  on the request path).
- **No write during authentication.** Sub commits `last_used_at` — and an
  unconditional rehash-on-use — inside a GET. There is no `last_used_at` column
  here, so the write cannot return.
- **No human requirement, no roles, no wildcard.** ERP refuses a credential
  without a `person_id`; a machine is not a person wearing a service label.

### Adoption is credential REISSUANCE, not a hash migration

A stored digest holds neither the raw key nor material to re-key from, so no
conversion or backfill exists. Both products must reissue. Sub's cutover is a
migration under that gate — it holds a legacy verifier — and ERP's is
additionally gated on resolving every active null/empty-scoped key. See the
kernel dossier's `local_copy_retirement`.

Composes and adopts no module.

## 0.1.0a89 — 2026-08-22

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `17e395d3` by release run
`32568273236`. Publication makes the provisioning participant contract and
the four commerce lineage allocations installable; it composes or adopts no
module.

Completes the product-neutral provisioning participant contract required by
Fulfillment, and allocates the four remaining commerce lineages. This is a new
kernel version because a88 is published and immutable. It publishes, composes
and adopts no module.

### Added

- Manifest-owned `provisioning_participants` declarations on both manifest
  shapes, giving Fulfillment one open vocabulary without a kernel-owned fixed
  provider list.
- Explicit participant and tenant/platform scope identity on
  `ProvisioningRequest`, plus `ProvisioningOutcomeEnvelope` for typed
  asynchronous observations.
- `ProvisioningProvider.compensate` and the closed
  `CompensationDisposition`/`CompensationResult` response contract. A
  participant decides whether reversal succeeded, was refused, is unsupported,
  or requires manual work; callers never invent an inverse operation.
- Matching deterministic fake/provider conformance coverage in
  `dotmac_kernel.testing`.
- `BILLING_MIGRATION_OWNER` (`mod_billing`, prefix `bi`),
  `COLLECTIONS_MIGRATION_OWNER` (`mod_coll`, `cl`),
  `ORDERS_MIGRATION_OWNER` (`mod_orders`, `or`) and
  `SUBSCRIPTIONS_MIGRATION_OWNER` (`mod_subscriptions`, `su`). With `sales`,
  allocated in a88 by the three-way `sa` arbitration, this completes the
  sell-to-collect chain so the whole set composes against one ledger and
  shares one floor. Recovered from a branch that carried 482 files against
  kernel a75 and was closed rather than rebased; these four rows were its only
  content main did not already have. Physical lineage identity only — no
  module is composed, published or adopted by the allocation.

### Changed

- `ProvisioningRequest` now requires `participant_code` and explicit `Scope`.
  This is an intentional pre-1.0 breaking change: ambient or nullable scope and
  unowned provider identities are no longer valid inputs.

## 0.1.0a88 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `8673a2d9` by release run
`32531270821`. Publication makes these physical namespace allocations
installable; it composes or adopts no module.

Splits canonical fingerprinting out of the persistence-backed idempotency owner,
allocates the independent tenant Fulfillment lineage, settles a three-way
contest for one migration prefix, and allocates the six remaining ADR-0040
capability lineages. This is a new kernel release because a86 is
already published and immutable.

### Added

- `dotmac_kernel.fingerprints` — a persistence-free module holding
  `fingerprint_of`. Stateless consumers can now use the canonical digest
  without importing the ORM models and database-backed idempotency ledger.
- `FULFILLMENT_MIGRATION_OWNER` — `mod_fulfillment`, revision prefix `fu`,
  branch label `fulfillment`. This allocates physical lineage identity only;
  it composes, publishes and adopts no Fulfillment module.
- `SALES_MIGRATION_OWNER` (`mod_sales`, prefix `sa`),
  `SUPPORT_ACCESS_MIGRATION_OWNER` (`mod_supportaccess`, prefix `sup`) and
  `SERVICE_ACCESS_POLICY_MIGRATION_OWNER` (`mod_serviceaccess`, prefix `sap`).
  Three unmerged candidate trains had each allocated `prefix="sa"`
  independently, and every one of them was green — no check a branch runs on
  itself can see a sibling branch, so uniqueness can only be settled in this
  canonical ledger. Arbitrated while all three are unreleased and a rename is
  still free: `sales` keeps `sa`, and the two access modules take three-letter
  prefixes rather than a second two-letter pair, because `sa`/`sp`/`sc` for
  three neighbouring access concepts is exactly the confusion a permanent
  database identity must not carry. All three are DORMANT allocations —
  physical lineage identity only, composing and adopting nothing.
- The six remaining ADR-0040 capability lineages, allocated together so every
  implementation branch composes against one ledger: Forms (`fm`,
  `mod_forms`), Workflow Runtime (`wr`, `mod_workflow`), Platform Health
  (`ph`, `mod_health`), Remote Access (`ra`, `mod_remoteaccess`), Compliance
  Reporting (`cr`, `mod_compliance`) and AI Operations (`ao`, `mod_aiops`).
  Support Access consumes the permanent (`sup`, `mod_supportaccess`) row from
  the `sa` arbitration above, so the seven-module cohort has one floor. This
  is namespace identity only: no module is published, adopted or authoritative
  because of this kernel change.

### Changed

- `dotmac_kernel.idempotency.fingerprint_of` is now a re-export of the
  persistence-free definition. Existing imports remain supported.

## 0.1.0a87 — NOT PUBLISHED SEPARATELY; INCLUDED IN 0.1.0a88

Carried the fingerprint seam and the Fulfillment allocation above. Never
dispatched: the `sa` arbitration landed on `main` before a87 was built, so the
version bumped to a88 rather than publishing an artifact whose changelog no
longer described its contents. No kernel artifact was ever built at this
version, and no consumer can pin it.

## 0.1.0a86 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `8b8e3d26` by release run
`32486232199`. Publication makes the physical namespace allocation
installable; it composes or adopts no module.

Allocates the tenant first-party web-analytics lineage (ADR-0055). Physical
namespace identity only; collection policy, origin admission and every
analytical behaviour stay in the optional module, and the reference assembly
composes none of it.

Its own number is required because a85 is registry-verified and tagged. The
a86 kernel is the first release candidate carrying the web-analytics row.

### Added

- `WEB_ANALYTICS_MIGRATION_OWNER` in `MIGRATION_OWNER_LEDGER`: schema
  `mod_webanalytics`, revision prefix `wa`, and branch label `web_analytics`.

## 0.1.0a85 — 2026-08-21

Published, registry-verified and tagged from exact protected-main revision
`b031010` by release run `32462383827`.

Allocates the ERP/Backoffice/general and ISP-essential tenant-module cohorts.
This is physical namespace identity only; every business decision remains in
its independently released module and no product composition or authority
cutover is implied.

Carries a84's two rows as well. a84 was authored first but never dispatched:
a85 reached `main` and was published while a84 was still unreleased, so the
Referrals and Reseller Management lineages became installable for the first
time HERE. Their modules floor at a85 for that reason, not at their own
allocation.

### Added

- Permanent migration owners for Accounting (`ac`), Analytics (`ay`), Banking
  (`bk`), Documents (`do`), Expenses (`ex`), Finance (`fn`), Inbox (`ib`),
  Party context (`pt`), Payables (`pa`), Payroll (`py`), Procurement (`pc`),
  Projects (`pj`), Records (`re`), Surveys (`sv`), Tax (`tx`) and Work Orders
  (`wo`). Documents does not reuse deployment-control's `dc`; Party does not
  reuse Payables' `pa`.
- Permanent migration owners for Customers (`cu`), Service Catalog (`sc`),
  Qualification (`qu`), Services (`se`), Usage (`us`), Usage Rating (`ur`),
  Service Access Policy (`sa`), Inbox Operations (`io`), Workforce (`wf`) and
  FX Policy (`fx`) (ADR-0058). Services uses `se` because Surveys already owns
  `sv`; the collision was resolved before either Services publication or
  product composition.

## 0.1.0a84 — NOT PUBLISHED SEPARATELY; INCLUDED IN 0.1.0a85

Allocates the independent tenant Referral and Reseller Management lineages. No
kernel behavior changes: two ledger rows and nothing else.

Never dispatched. a85 landed on `main` and published first, carrying these two
rows with it, so no kernel artifact was ever built at this version — the same
shape as a53..a55, a74..a76, a78..a80 and a82. `dotmac-referrals` and
`dotmac-reseller-management` therefore floor at `>=0.1.0a85`, the first
INSTALLABLE kernel carrying these allocations; a floor naming this version
would be unresolvable
(`tests/architecture/test_kernel_version_sync.py`'s
`UNPUBLISHED_ALLOCATION_FLOORS`).

### Added

- `REFERRALS_MIGRATION_OWNER` — `mod_referrals`, revision prefix `rf`, branch
  label `referrals`. `dotmac-referrals` 0.1.0a1 declares the matching manifest,
  tenant tables and root lineage in the same change (ADR-0040).
- `RESELLER_MANAGEMENT_MIGRATION_OWNER` — `mod_reseller`, revision prefix `rm`,
  branch label `reseller_management`. `dotmac-reseller-management` 0.1.0a1
  declares the matching manifest, tenant tables and root lineage in the same
  change (ADR-0040).

## 0.1.0a83 — 2026-08-20

Published, registry-verified and tagged from exact protected-main revision
`4cfdcd7` by release run `32357917582`.

Allocates the tenant positioning lineage (ADR-0039). Physical namespace
identity only; every positioning behaviour stays in the optional module, and
the reference assembly composes none of it.

Its own number rather than a twelfth row in a82: a82 is already on `main` and
its entry states what it allocated, so growing it would make a published record
describe content it never carried — even though neither version is tagged yet.

### Added

- `POSITIONING_MIGRATION_OWNER` in `MIGRATION_OWNER_LEDGER`: schema `mod_pos`,
  revision prefix `po`, and branch label `positioning`.

## 0.1.0a82 — NOT PUBLISHED SEPARATELY; INCLUDED IN 0.1.0a83

Allocates the eleven independent network-cohort lineages in one release
(ADR-0036, ADR-0037, ADR-0038). This is physical namespace identity only; every
behaviour stays in its own optional module, and no module here is composed by
the reference assembly.

One release rather than eleven because the allocations have no ordering between
them: each is a fresh schema, prefix and branch label that collides with nothing
else in the ledger, and eleven stacked bumps would mint ten version numbers no
installer could ever resolve — the a74..a76 and a78..a80 history this changelog
already records.

### Added

- `INVENTORY_MIGRATION_OWNER`: schema `mod_inventory`, prefix `iv`, branch label
  `inventory`.
- `ASSETS_MIGRATION_OWNER`: schema `mod_assets`, prefix `as`, branch label
  `assets`.
- `IPAM_MIGRATION_OWNER`: schema `mod_ipam`, prefix `ip`, branch label `ipam`.
- `NETWORK_INVENTORY_MIGRATION_OWNER`: schema `mod_netinv`, prefix `ni`, branch
  label `network_inventory`.
- `NETWORK_OBSERVABILITY_MIGRATION_OWNER`: schema `mod_netobs`, prefix `no`,
  branch label `network_observability`.
- `NETWORK_TOPOLOGY_MIGRATION_OWNER`: schema `mod_nettop`, prefix `nt`, branch
  label `network_topology`.
- `NETWORK_ASSURANCE_MIGRATION_OWNER`: schema `mod_netassure`, prefix `na`,
  branch label `network_assurance`.
- `NETWORK_CONTROL_MIGRATION_OWNER`: schema `mod_netctrl`, prefix `nc`, branch
  label `network_control`.
- `FIBER_PLANT_MIGRATION_OWNER`: schema `mod_fiber`, prefix `fp`, branch label
  `fiber_plant`.
- `NETWORK_ACCESS_MIGRATION_OWNER`: schema `mod_netaccess`, prefix `nac`, branch
  label `network_access`.
- `PON_ACCESS_MIGRATION_OWNER`: schema `mod_pon`, prefix `pn`, branch label
  `pon_access`.

## 0.1.0a81 — 2026-08-20

Published, registry-verified and tagged from exact protected-main revision
`8f99413` by release run `32346291258`.

Allocates the independent tenant website-composition lineage. This is physical
namespace identity only; site behavior remains in the optional module.

### Added

- `SITES_MIGRATION_OWNER` in `MIGRATION_OWNER_LEDGER`: schema `mod_sites`,
  revision prefix `si`, and branch label `sites`.

## 0.1.0a80 — NOT PUBLISHED SEPARATELY; INCLUDED IN 0.1.0a81

Allocates the independent tenant publication-lifecycle lineage. This is
physical namespace identity only; publication behavior remains in the optional
module.

### Added

- `PUBLISHING_MIGRATION_OWNER` in `MIGRATION_OWNER_LEDGER`: schema
  `mod_publishing`, revision prefix `pb`, and branch label `publishing`.

## 0.1.0a79 — NOT PUBLISHED SEPARATELY; INCLUDED IN 0.1.0a81

Allocates the independent tenant editorial-content lineage. This is physical
namespace identity only; content behavior remains in the optional module.

### Added

- `CONTENT_MIGRATION_OWNER` in `MIGRATION_OWNER_LEDGER`: schema `mod_content`,
  revision prefix `ct`, and branch label `content`.

## 0.1.0a78 — NOT PUBLISHED SEPARATELY; INCLUDED IN 0.1.0a81

Allocates the immutable tenant-plane database identity for the independently
installable `dotmac-media-observations` module.

### Added

- `MEDIA_OBSERVATIONS_MIGRATION_OWNER`, owning schema `mod_mediaobs`, migration
  prefix `mo`, and Alembic branch `media_observations`. The allocation adds no
  media behavior to the kernel; it only lets the package register its own
  namespace and lineage without collision.

### Changed

- The supported SQLite unit-test harness now keeps up to ten module namespaces
  as attached databases and maps only collision-free overflow to SQLite's
  qualified `main` namespace. This preserves the fast service-logic lane after
  the module registry crosses SQLite's hard attachment limit; namespace and
  isolation proofs remain PostgreSQL gates.

## 0.1.0a77 — 2026-08-19

Allocates the independent brand-profile module lineage. No kernel behaviour
changes: one ledger row and nothing else.

### Added

- `BRAND_PROFILES_MIGRATION_OWNER` — `mod_brand`, prefix `bp`, branch label
  `brand_profiles`. Genuinely dual-plane with a named assembly on each side
  today: Sub on the tenant plane (the 897-LOC extraction source) and the vendor
  control plane on the platform plane, which is the OEM case and the only one
  needing host bindings. `dotmac-brand-profiles` 0.1.0a1 declares the matching
  manifest in the same change (ADR-0026 § 8).

## 0.1.0a76 — 2026-08-19

Allocates the independent deployment-control module lineage. No kernel behaviour
changes: one ledger row and nothing else.

### Added

- `DEPLOYMENT_CONTROL_MIGRATION_OWNER` — `mod_deploy`, prefix `dc`, branch label
  `deployment_control`. Platform plane only, for a reason close to tautological:
  a module that decides what a fleet of deployments should run cannot live inside
  one of those deployments. `dotmac-deployment-control` 0.1.0a1 declares the
  matching manifest in the same change (ADR-0026 § 8).

## 0.1.0a75 — 2026-08-19

Allocates the independent licensing module lineage. No kernel behaviour changes:
one ledger row and nothing else.

### Added

- `LICENSING_MIGRATION_OWNER` — `mod_licensing`, prefix `li`, branch label
  `licensing`. Platform plane only, and for this module the plane is a security
  boundary rather than an absent consumer: issuance must not live inside the
  deployment it authorises, and the receiving half already verifies offline
  through `dotmac_kernel.licensing`. `dotmac-licensing` 0.1.0a1 declares the
  matching manifest in the same change (ADR-0026 § 8).

## 0.1.0a74 — 2026-08-19

Allocates the independent commercial-agreement module lineage. No kernel
behaviour changes: this release adds one ledger row and nothing else, which is
what ADR-0017's moratorium permits — an allocation is physical identity, not a
facility, and nothing consumes it but the module it names.

### Added

- `COMMERCIAL_AGREEMENTS_MIGRATION_OWNER` — `mod_agreements`, prefix `cg`,
  branch label `commercial_agreements`. Platform plane only; ADR-0057 § 7
  derives it from the vendor control plane as the one consumer that exists
  today. `dotmac-commercial-agreements` 0.1.0a1 declares the matching manifest
  in the same change, so the row is never a reservation without code behind it
  (ADR-0026 § 8).

## 0.1.0a73 — 2026-08-19

Makes caller-session kernel services safe for independently assembled products.
Consent, delivery, idempotency and external-identity operations no longer import
the eager kernel database owner merely to create a SAVEPOINT, so an adopter can
provide its own session without constructing a second engine/session runtime.

### Changed

- Moved the savepoint implementation to a private, engine-free transaction
  mechanic. `dotmac_kernel.db.conflict_savepoint` remains the supported public
  spelling and is re-exported unchanged; `dotmac_kernel.db` remains the sole
  kernel session and transaction-boundary authority.
- Raised `dotmac-campaigns`' kernel floor to this release because its Sub-first
  adoption consumes consent, idempotency and delivery through Sub's own session.
- Corrected the historical campaign allocation record: immutable tag a71 does
  not contain `CAMPAIGNS_MIGRATION_OWNER`; a72 is the first published tag that
  does, so a72 is the allocation floor beneath this capability raise.

## 0.1.0a72 — 2026-08-19

Allocates the independent campaign and durable-timer module lineages and adds
the declaration surface the timer output-routing contract requires. These are
allocations and a vocabulary guard, not second campaign or timer engines in the
kernel.

### Added

- `DURABLE_TIMERS_MIGRATION_OWNER` in `MIGRATION_OWNER_LEDGER`: schema
  `mod_timers`, revision prefix `dt`, branch label `durable_timers`. The module
  owns timer identity, generation and terminal evidence; it consumes the
  existing `outbox_relay.v1` prerequisite for delivery mechanics.
- `CAMPAIGNS_MIGRATION_OWNER`: schema `mod_campaigns`, revision prefix `ca`,
  branch label `campaigns`. Although the a71 changelog prematurely described
  this row, immutable release-tag inspection confirms a72 first published it.
- A manifest-declared outbox event-type registry so timer outputs fail closed
  on an undeclared routing code instead of enqueueing work no consumer owns.

## 0.1.0a71 — 2026-08-18

Allocates the independent tenant-only people lineage, names and proves the
Party-person catalogue consumed by employment-directory modules, and keeps
optional-package imports and large test assemblies independent of database
configuration and SQLite's ten-attachment ceiling.

### Added

- `party_person_catalog.v1`, covering the required `public.parties` and
  `public.party_persons` columns, keys, relationship, forced tenant RLS,
  tenant-policy marker, and `app_user` read posture without coupling consumers
  to unrelated Party extensions.
- `verify_party_person_catalog`, a live-catalog verifier that refuses a stamped,
  aliased, unprotected, unusable, or structurally incompatible provider.
- `PEOPLE_MIGRATION_OWNER`: `pe`, branch `people`, schema `mod_people`.

### Changed

- Defers the canonical conflict-savepoint import in consent and idempotency
  write paths until execution, so independently installable module contracts
  can be imported before an assembly configures `DATABASE_URL`.
- `dotmac_kernel.testing.create_test_engine(tables=...)` can now create an
  explicit assembly/package metadata slice. This keeps qualified SQLite module
  schemas while preventing test collection of uncomposed packages from
  exhausting SQLite's ten attached-database slots.
- The reference assembly binds the effect to kernel `0003_party_identity`;
  installable modules continue to name only the effect.

## 0.1.0a70 — 2026-08-18

Removes the tenant-audit actor compatibility derivation after every known
production caller migrated to the canonical identity pair.

### Breaking

- `write_audit_event` now requires `actor_type` explicitly. For every
  non-system actor, `actor_id` must also be explicit. `actor_party_id` remains
  optional accountability enrichment but no longer manufactures either
  canonical field.
- `resolve_audit_actor` now raises `MissingAuditActorError` for both former
  fallback shapes: Party-only, and `actor_type="user"` plus Party without an
  `actor_id`. This prevents a Party that owns an API key from being silently
  recorded as the acting user.

### Changed

- Migrates all nine remaining Starter assembly callers in Licensing, RBAC and
  Settings. Template Studio's nine callers were migrated earlier, and
  `dotmac_workspace` PR #10 migrated the last two external callers before this
  public contract changed.
- Replaces the Template-Studio-only caller guard with a 20-call production
  census across the assembly and every shipped package. The guard requires a
  literal actor kind and the applicable explicit identifier, with negative
  controls for prose, Party-only calls and kind-only user calls.
- Corrects the a42 compatibility rationale: Template Studio had never been
  released. That false premise was removed first; Workspace then exposed two
  real independently deployed consumers, and Starter's broader sweep exposed
  nine local callers the narrower guard had missed. No compatibility claim is
  now inferred from one package's caller list.

## 0.1.0a69 — 2026-08-18

Makes route-guard imports safe during package discovery without moving
transaction authority out of `dotmac_kernel.db`.

### Changed

- `dotmac_kernel.deps.get_db` and `get_platform_db` are thin generator adapters
  that import and enter the existing transaction owners only when FastAPI
  resolves a request dependency. Importing a module manifest that references a
  router therefore no longer constructs an engine or requires `DATABASE_URL`.
- `dotmac_kernel.web_deps` consumes the same adapter object, preserving FastAPI
  dependency-override identity.
- `idempotency_key` defers importing the idempotency owner until validation is
  requested; reading the guard module no longer reaches the eager engine
  through `conflict_savepoint`.
- The package-root no-database import gate now covers every distribution with
  no exemption. Delegation tests prove the adapters still enter, yield from and
  close the canonical transaction owners.

## 0.1.0a68 — 2026-08-17

Names and proves the platform-only audit storage consumed by installable
control-plane modules.

### Added

- `platform_audit_log.v1`, covering the full `public.platform_audit_events`
  shape and usable defaults, actor foreign key and non-unique/non-partial lookup
  index, absence of RLS, complete tenant
  role isolation, and the online `platform_api` role's append-only
  `SELECT`+`INSERT` posture.
- `verify_platform_audit_log`, with real-PostgreSQL proofs that break each
  observable individually and a sensitivity companion showing a table-name
  check misses every nonexistence defect.
- Kernel migration `0026_platform_audit_log`, which removes the historical
  `UPDATE`/`DELETE` grants and every column-level mutation path before granting
  `platform_api` only the operations the writer uses.

### Fixed

- Publishes the named contract required for `dotmac-integration` and
  `dotmac-entitlement-allocation` to declare and verify the audit table in the
  immediately following consumer slice. Their floors stay unchanged until
  this kernel version is released and therefore resolvable.
- `write_platform_audit_event` now rejects action codes absent from the active
  manifest registry before adding a row; platform modules' `audit_actions`
  declarations are therefore an enforced vocabulary rather than documentation.

## 0.1.0a67 — 2026-08-16

Two changes, because the version was still unpublished when the second
landed. Publishing them separately was not available: the release lane
publishes the version the repository currently declares, so bumping past an
unreleased a67 would have left it declared by nothing.

### Part 1 — the outbox relay is a declarable prerequisite

Names the outbox relay as a declarable prerequisite: `outbox_relay.v1`
(`dotmac_kernel.prerequisites`), with its live verifier
(`dotmac_kernel.migrations.verify.verify_outbox_relay`). Additive — one new
spec, one new verifier, no schema change, no existing behaviour changed.

The gap it closes is the same one `idempotency_ledger.v1` closed one release
earlier, found this time BEFORE a consumer shipped rather than after. ADR-0030
§ 4a rules that `dotmac-durable-timers` is a selectable dual-plane module that
REUSES the kernel relay for claim, lease, retry and dead-letter instead of
shipping a second claim loop. A module cannot declare a dependency on a facility
the kernel has never named, so that ruling was unimplementable: the relay is a
RUNTIME effect, nothing in a consuming lineage's DDL touches it, and an
undeclared consumer would migrate cleanly against an adopter running its own
lineage and die on its first claim.

### Added

- `OUTBOX_RELAY_V1` in `KERNEL_PREREQUISITES`. Both planes in one spec, on the
  same structural grounds as the ledger: `dotmac_kernel.messaging` publishes
  `enqueue_event`/`enqueue_platform_event` and `claim_batch`/
  `claim_platform_batch` from one module, and `messaging.platform_relay` imports
  `RelayPolicy`, `FailureOutcome` and `_backoff_seconds` from `messaging.relay`
  — so a consumer cannot take the tenant half without linking code that
  references the platform table and its function pair. Supplied here by kernel
  `0008` (the tenant table), `0011` (lease columns, reclaim index, tenant
  `SECURITY DEFINER` pair, `outbox_dispatcher`) and `0012` (the whole platform
  peer); a binding names `0012_platform_outbox`, the revision after which the
  effect is whole.
- `verify_outbox_relay`, which checks the whole summary rather than the table
  names. Half of this contract is PRIVILEGE, not shape — a provider can supply
  both tables, both function pairs and every index, grant the dispatcher
  `SELECT`, and have handed a NOBYPASSRLS role every tenant's events. So it
  verifies, per plane: the table; the full column contract (the lease columns
  `leased_by`/`leased_at`, the retry columns `attempts`/`available_at`/
  `last_error` with `available_at` defaulted, and `status`, which is where the
  dead-letter outcome lives); the `(status, available_at)` claim index and the
  `(status, leased_at)` stale-lease reclaim index; the claim/settle pair by
  exact signature; that each function is `SECURITY DEFINER`, **owned by
  `app_admin`**, and carries an **empty `search_path`**; that the dispatcher
  role exists NOBYPASSRLS/NOSUPERUSER, may EXECUTE its own pair, and holds no
  table *or column* privilege on the relay table; that `PUBLIC` may not EXECUTE;
  and the plane posture — FORCEd RLS under a policy keyed on
  `app_current_tenant_id()` on the tenant plane, no policy at all plus a revoked
  `app_user` grant on the platform peer.

  An unpinned `search_path` is a refusal, not a warning: a `SECURITY DEFINER`
  function without one resolves unqualified names through the caller's path, so
  anything the caller can shadow runs with the definer's privilege.

- `tests/test_outbox_relay_prerequisite.py` — one positive PostgreSQL proof
  against the migrated catalogue, 25 hostile cases that break one observable
  each inside a rolled-back transaction and assert the specific refusal for that
  observable, and a weak-verifier companion that runs a `has_table`-only
  verifier over the same 25 breaks. It passes **23 of the 25**. The companion
  asserts an exact id set in both directions, so it fails if a break stops
  breaking AND fails if `verify_outbox_relay` is ever weakened.

### Fixed

- `_assert_columns`'s per-column loop shadowed its `name` argument with the
  COLUMN name, so every per-column refusal — wrong type, wrong length, wrong
  nullability, missing server default — passed a column name to `binding_for`
  and surfaced as `InvalidPrerequisiteNameError: prerequisite 'leased_at' must
  match ...` instead of the shape mismatch. Present since a66 and unreachable by
  any test then shipped: the only column case exercised was a dropped column,
  which the whole-set branch above the loop catches. `tenant_scope_catalog.v1`
  and `idempotency_ledger.v1` were affected too; both now report correctly.

### Adopting

A module that calls into `dotmac_kernel.messaging`'s relay — `claim_batch`,
`record_success`, `record_failure`, or their platform peers — adds
`"outbox_relay.v1"` to its manifest `requires` and to the requires tuple its
root migration verifies; an assembly binds it to the revision that supplies the
relay (kernel `0012_platform_outbox` here). Existing modules are unaffected
until they declare it.

### Part 2 — session provenance and selective revocation

Session provenance and selective revocation. `auth_sessions` gains
`external_identity_binding_id UUID NULL`: WHICH external identity binding
produced this session. This closes the contract `external_identity`'s module
docstring has carried as "deferred" since a63, and that docstring now records
what shipped against what was promised.

Before this, `disable_external_identity_binding` stopped FURTHER logins but left
every session already issued from the binding working until it expired.

### Changed

- `disable_external_identity_binding` REVOKES those sessions itself, in the same
  transaction. There is no opt-out flag: the contract's wording was *disabling
  and revoking must not be two calls a caller can do half of*, and a flag whose
  off position leaves live sessions for a disabled identity is not flexibility.
- Its read is now an explicit `SELECT … FOR UPDATE`. **This is a correction, not
  a tidy-up.** The previous implementation used `db.get`, which takes no lock,
  while its docstring claimed the eventual `UPDATE` serialised it. It did not: a
  login already inside `finalize_external_login` could commit its session AFTER
  this transaction scanned for sessions to revoke, and that session would
  survive its own binding's disablement.

### Added

- `auth_sessions.external_identity_binding_id`, migration
  `0025_session_provenance`. NULL means provenance ABSENT (a password login),
  never provenance unknown — which is why the FK is `ON DELETE RESTRICT` and not
  `SET NULL`; the latter would convert known provenance into the shape of
  absent provenance while leaving the session live.
- The FK carries `party_id`:
  `(tenant_id, party_id, external_identity_binding_id)` →
  `(tenant_id, party_id, id)`, with a matching unique on the binding side. A
  `(tenant_id, binding_id)` FK would permit a session for one party to cite
  another party's binding in the same tenant, and selective revocation would
  then revoke the wrong person.

### Not added

`revoke_sessions_for_binding` is PRIVATE (`_revoke_sessions_for_binding`).
Nothing outside `disable_external_identity_binding` needs it, and revoking
without disabling would leave the binding free to mint a replacement session
immediately — an operation nobody has asked for and a footgun if offered.

Additive and backward compatible: the column is nullable with no default, every
existing session reads as a password login, and an assembly that does not stamp
it keeps working — it simply cannot benefit from selective revocation. Stamping
is the assembly's job because the assembly mints the session; the kernel can make
the correct thing easy and say what skipping it costs, and cannot enforce it.

## 0.1.0a66 — 2026-08-15

Names the at-most-once ledger as a declarable prerequisite:
`idempotency_ledger.v1` (`dotmac_kernel.prerequisites`), with its live verifier
(`dotmac_kernel.migrations.verify.verify_idempotency_ledger`). Additive — one
new spec, one new verifier, no schema change, no existing behaviour changed.

The gap it closes: `dotmac_kernel.idempotency` writes
`public.idempotency_records` / `public.platform_idempotency_records` at REQUEST
time, and nothing in a consuming module's DDL touches them. There was therefore
no name for a module to declare, so `dotmac-numbering` (`0.1.0a1`) consumed the
ledger while declaring only the two effects its own DDL needed. Against an
adopter that runs its own tenant lineage and never ran the kernel's, that
module passes every gate, migrates cleanly, and raises `UndefinedTable` on its
first allocation — found by the ERP adoption dossier
(`docs/inventories/numbering-erp-adoption-slice.md`), not by any test.

ADR-0027 says a plane declares its own prerequisites. A runtime dependency is
still a dependency; it was undeclarable, which is a kernel defect rather than a
module one.

### Added

- `IDEMPOTENCY_LEDGER_V1` in `KERNEL_PREREQUISITES`. Both planes in one spec:
  `dotmac_kernel.idempotency` publishes `execute_once` and
  `execute_once_platform` from one module, so a consumer cannot take the tenant
  half without linking code that references the platform table.
- `verify_idempotency_ledger`, checking existence, the full column contract
  (including `fingerprint` as its own nullable column — ADR-0014 § 3's rejected
  overloaded-`ref_id` shape), the unique key on each plane, the `expires_at`
  index, and the plane posture: FORCEd RLS on the tenant ledger, none on the
  platform peer.

### Changed

- `_assert_columns` takes the prerequisite name instead of hard-coding
  `tenant_scope_catalog.v1`. Two specs now describe table shapes, and a shared
  helper naming the wrong one sends a reviewer to the wrong provider.

### Adopting

A module that calls `execute_once` / `execute_once_platform` adds
`"idempotency_ledger.v1"` to its manifest `requires` and to the requires tuple
its root migration verifies; an assembly binds it to the revision that supplies
the tables (kernel `0018_idempotency_one_owner` here). Existing modules are
unaffected until they declare it.

## 0.1.0a65 — 2026-08-15

Allocates the `numbering` migration owner: schema `mod_numbering`, revision
prefix `nu`, branch label `numbering`. Additive — one ledger row, no schema
change, no existing behaviour changed.

The row exists because `dotmac-numbering` is being built (ADR-0030 build-order
step 5, the first enabling owner of the Cloud commerce programme). A module
cannot register at all without its ledger row, so the allocation is the
module's kernel floor.

Dual-plane by declaration: a tenant allocates its own document series, and the
control plane allocates vendor-side series no tenant may read. ADR-0023 wants
both planes named rather than one inferred from a missing tenant column.

## 0.1.0a64 — 2026-08-15

Closes the window between deciding an external login and issuing the session it
produces. Additive — one new function, no schema change, no existing behaviour
changed.

### Added

- `dotmac_kernel.external_identity.finalize_external_login(db, *, tenant,
  provider_binding, issuer, subject) -> ResolvedExternalIdentity | None`. The
  ONE operation a caller may end a session on: it takes the binding `SELECT …
  FOR UPDATE`, re-checks `is_active` and the party's own state (`is_active`,
  `party_type == person`) while holding that lock, stamps
  `last_authenticated_at`, and returns the party — so the caller mints its
  session in the same transaction with the row still held. Same parameters and
  same return shape as `resolve_external_identity`, so moving a caller off the
  racy pair is one identifier.

### The defect it fixes

`resolve_external_identity` then issue-your-own-session is two statements, and
an administrator can disable the binding between them. The result is a live
session derived from an identity revoked before that session existed — and both
halves look successful: the row is inactive, every later resolution refuses, and
the session the disable existed to prevent outlives it.

Returning `binding_id` from a resolution did NOT close this, and 0.1.0a63's note
that it did was wrong on that point. It removed a redundant READ; the window is
between a read and the write that depends on it, and a value carried across the
window is still a value read before it.

The lock closes it because the disable path's own `UPDATE` needs the same row
lock. Either the login holds it first (a session is issued; the disable commits
behind it) or the disable holds it first (the login blocks, re-reads
`is_active = False` under the lock, and refuses). No interleaving mints a
session from a binding that was already inactive when the login took the lock.

Two details are load-bearing: the locking read matches on the identity tuple
alone and re-checks `is_active` in Python, so the re-check is visible and does
not silently stop being one under an isolation level that raises rather than
re-evaluates; and both reads use `populate_existing=True`, because a lock that
guards an attribute cached from before the concurrent disable is worse than no
lock — it looks correct.

### Deprecated

- `record_external_authentication`. It stamps a decision the caller already
  made, which is exactly the second half of the racy pair. It is NOT deleted:
  recording that an already-authenticated principal exercised a binding again
  (a step-up ceremony that mints no session) is a real use with nothing to
  linearize. No consumer in the fleet has that shape today, so it is REMOVED in
  the next minor unless one appears and is named in its docstring.

### Not included, and why

- **Session provenance and selective revocation.** Retracting a session issued
  BEFORE a disable needs the session to record which binding produced it. That
  spans a kernel migration, a new kernel revocation operation and the
  assembly's own issuance path (`AuthSession` is minted by the assembly), so
  the contract is written down in the module docstring — nullable
  `auth_sessions.external_identity_binding_id` with a composite FK,
  `finalize_external_login`'s `binding_id` as its only source, revocation
  taking the same row lock in the same transaction as the disable, selective
  scope only — and left to its own slice. Global logout is explicitly out of
  scope.
- **A lock on `parties`.** `finalize_external_login` re-reads the party under
  the binding's lock, so it sees every deactivation committed before that
  point, but it does not lock the party row: that row has many other writers,
  and a login locking binding-then-party would deadlock against any transaction
  touching a party before its binding. The residual window has the same answer
  as the one above — revoke the sessions, do not lock the world.

### Proof

`tests/unit/test_external_identity.py` covers the logic and discloses that the
unit lane cannot see the lock at all (SQLite compiles `FOR UPDATE` away).
`tests/test_external_identity_login_race.py` is the bounded two-session Postgres
canary: a disable that holds the lock first forces the login to refuse even
though the login had already read the binding as active, and a login that holds
it first forces the disable to commit behind it. Every wait is bounded
(`lock_timeout`, `statement_timeout`, `Barrier.wait(timeout=)`,
`Future.result(timeout=)`).

## 0.1.0a63 — 2026-08-15

Adds the external-identity binding contract: the LOCAL half of federated login.
Additive — one new table, one new module, no existing behaviour changes.

### Added

- `external_identity_bindings` (migration `0024_external_identity_bindings`) and
  `dotmac_kernel.models.ExternalIdentityBinding`. A verified external subject,
  bound to one local `Party`, with the evidence of who bound it and why.
- `dotmac_kernel.external_identity` — `resolve_external_identity`,
  `bind_external_identity`, `disable_external_identity_binding`,
  `record_external_authentication`, and the `ResolvedExternalIdentity` result.
  Resolution returns the party AND the `binding_id` that authorised it, so a
  caller can stamp `last_authenticated_at` without re-running the same lookup —
  a second query could return a different row if the binding changed in
  between, which would mean the row that authorised the login is not the row
  that records it.

### The boundary

This module answers exactly one question: *this provider registration says it
authenticated subject S at issuer I — which local party is that, in this
tenant?* It holds **no protocol** (no HTTP, no discovery, no JWKS, no token
parsing — it takes strings a caller has already verified), reads **no external
authorization** (roles, groups and scopes from the provider are not stored or
mapped), and **provisions nothing** — an unbound subject resolves to `None`, and
there is deliberately no match-by-email fallback, because email-based linking is
account takeover with a convenience argument.

`provider_binding` names WHICH configured provider registration the caller
completed a ceremony against. It is the caller's own configuration, not a string
parsed from a token; `issuer` is recorded as corroboration and selects nothing
on its own. Resolution keys on the whole tuple, so the deciding component is the
one that did not arrive inside the credential being verified. It is a plain
string, not an ADR-0008 declaration — the line ADR-0026 §4 draws for
`policy_code`: an operator configures a provider, and a manifest entry would put
a release between them and their own IdP.

### Sources (hard rule 24)

`docs/inventories/external-identity-sources.md`. `module ← ERP`
(`federated_identities`, its written contract and its no-auto-provision refusal)
with named Sub deltas (the binding-as-discriminator from
`authentication_bindings`, the CHECK-forced evidence pair). Neither product has
both halves, and **neither has tenant isolation** — ERP's table has no tenant
column at all, so its `(issuer, subject)` uniqueness is global across every
organization; Sub's migration 527 states `- no NOT NULL, no RLS` outright. Hard
rule 11 lands here in one migration, proven by
`tests/test_external_identity_isolation.py`.

### Not included

No provider-registration table, and no OIDC client. The first is a second
contract whose secret half is governed by ADR-0009; the second is a separate
decision, and the inventory records why ERP's implementation does not qualify as
a source for it: its signature and claim validation are monkeypatched out in
every existing test. Its production adoption is separately unverified — the
repository cannot prove absence.

## 0.1.0a62 — 2026-08-15

Adds the authentication-neutral permission seam. Additive: no signature, status
code or response body changes on any existing surface.

### Added

- `dotmac_kernel.deps.authorize_party(db, *, tenant, party, code)` — the ONE
  permission decision, with the authentication removed. Resolves a declared code
  to its `default_roles` and asks the membership query; raises
  `UndeclaredPermissionError` for an undeclared code rather than returning
  `False`, so a typo cannot masquerade as a routine refusal.
- `dotmac_kernel.deps.permission_guard(code, *, authenticated_party, denied)` —
  a route dependency over `authorize_party` for ANY authentication. The two
  parameters are the only things the surfaces genuinely disagree about: how the
  actor is proved, and what a refusal looks like. Guards built here carry the
  same `PERMISSION_CODE_ATTR` stamp `create_app` validates at boot.
  `denied` answers the authorization question and must not redirect to login —
  it runs only after authentication succeeded, so a redirect loops against a
  login page that finds a valid session.

### Changed

- `require_permission(code)` is now `permission_guard` bound to the bearer flow
  and holds no decision of its own. Behaviour is unchanged — same 403, same
  boot-time stamp, same fail-closed `UndeclaredPermissionError` — and it stays
  the right guard for a JSON API route.

### Why

`dotmac_workspace` (ADR-0021's third plane) authenticates with its own
`dmws_session` cookie, deliberately not the `access_token` a product portal
reads. Its adoption blocker B1 recorded that neither existing seam fit:
`require_permission` was welded to the bearer header and answered a browser with
a bare 401, while `web_deps.require_web_auth` read the wrong cookie and
hardcoded the `"admin"` role instead of consulting a declared permission. The
only move left was for the assembly to hand-roll the role query — a private copy
of an authorization check, which is how a plane falls behind a kernel security
fix (the failure ADR-0015 recorded against academy).

The seam is the same shape `authenticate_request` already has one layer down:
one implementation, reached by every surface, with the transport-specific parts
passed in. `tests/architecture/test_permission_seam_is_single.py` holds it to
one code→roles binding; `tests/unit/test_permission_seam.py` proves a foreign
cookie name reaches the decision a bearer header reaches.

This release adds no table, no migration and no namespace allocation.
Replaces a60's implicit plane selector with the explicit assembly contract in
ADR-0028. **a60 was published**, so this is a breaking change to a released
surface rather than a pre-publication correction — see "Migrating from a60". A prerequisite binding names a provider; it never chooses
which tables a product intends to install.

### Added

- `ModulePlane`, `ModulePlaneSelection` and
  `ProductAssemblySpec.module_planes`: a selectable module requires one
  explicit per-assembly choice.
- `ModuleManifest.platform_requires` and `supported_plane_sets`: the module
  declares common/tenant/platform effects plus every plane combination its one
  lineage can actually build. An empty declaration preserves atomic behaviour.
- Static and live-catalog gates derive mandatory bindings and expected tables
  from that explicit selection. The static gate also proves a selectable
  lineage's reachable upgrade path consumes its own selection.

### Changed

- `resolve_depends_on(..., module=..., tenant=..., platform=...)` emits edges
  for the selected planes and fails when any selected requirement is unbound.
- Provider availability no longer controls migration DDL. This is the Vendor CP
  canary: kernel 0001 truthfully supplies a tenant catalogue, while the product
  can explicitly install only a module's platform plane.

### Migrating from a60

`tenant_requires` still exists and still means the same thing, so a manifest
needs no edit to keep compiling. What changed is who decides: a60 built the
tenant plane whenever its prerequisite happened to be bound, and a61 builds it
only when the assembly SELECTS it.

A consumer on a60 must, in one change:

1. add `supported_plane_sets` to each dual-plane manifest it owns;
2. add a `ModulePlaneSelection` to its `ProductAssemblySpec` for every selectable
   module — a missing one is a hard error, deliberately, because silence is what
   a60 mistook for intent; and
3. replace any `all_bound(...)` plane test in its lineages with
   `selected_module_planes(...)`.

`is_bound` / `all_bound` remain for asking whether a provider exists, which is a
legitimate question. They are no longer a legitimate way to choose DDL.

## 0.1.0a61 — 2026-08-14

Replaces a60's implicit plane selector with the explicit assembly contract in
ADR-0028. **a60 was published**, so this is a breaking change to a released
surface rather than a pre-publication correction — see "Migrating from a60". A prerequisite binding names a provider; it never chooses
which tables a product intends to install.

### Added

- `ModulePlane`, `ModulePlaneSelection` and
  `ProductAssemblySpec.module_planes`: a selectable module requires one
  explicit per-assembly choice.
- `ModuleManifest.platform_requires` and `supported_plane_sets`: the module
  declares common/tenant/platform effects plus every plane combination its one
  lineage can actually build. An empty declaration preserves atomic behaviour.
- Static and live-catalog gates derive mandatory bindings and expected tables
  from that explicit selection. The static gate also proves a selectable
  lineage's reachable upgrade path consumes its own selection.

### Changed

- `resolve_depends_on(..., module=..., tenant=..., platform=...)` emits edges
  for the selected planes and fails when any selected requirement is unbound.
- Provider availability no longer controls migration DDL. This is the Vendor CP
  canary: kernel 0001 truthfully supplies a tenant catalogue, while the product
  can explicitly install only a module's platform plane.

### Migrating from a60

`tenant_requires` still exists and still means the same thing, so a manifest
needs no edit to keep compiling. What changed is who decides: a60 built the
tenant plane whenever its prerequisite happened to be bound, and a61 builds it
only when the assembly SELECTS it.

A consumer on a60 must, in one change:

1. add `supported_plane_sets` to each dual-plane manifest it owns;
2. add a `ModulePlaneSelection` to its `ProductAssemblySpec` for every selectable
   module — a missing one is a hard error, deliberately, because silence is what
   a60 mistook for intent; and
3. replace any `all_bound(...)` plane test in its lineages with
   `selected_module_planes(...)`.

`is_bound` / `all_bound` remain for asking whether a provider exists, which is a
legitimate question. They are no longer a legitimate way to choose DDL.

## 0.1.0a60 — 2026-08-14

**Published, then superseded by a61.** The implementation made an
unbound `tenant_requires` entry select the platform-only shape. Direct inventory
proved Vendor CP actually composes kernel 0001 and therefore has the tenant
catalogue, so binding availability was the wrong fact and could not distinguish
an intentional platform-only installation from an accidental missing binding.

Lets a dual-plane module install into an assembly that can operate only one of
its planes (ADR-0027). Demand-pulled: `dotmac-approvals` could not be adopted by
the vendor control plane at all, because one lineage with one flat `requires`
list demanded a tenant catalogue in order to create ANY table — and a control
plane has none, permanently and by design.

### Added

- `ModuleManifest.tenant_requires` — effects only the TENANT plane needs,
  declared beside the mandatory `requires`. A name in both lists is an error: it
  reads as mandatory and behaves as optional.
- `prerequisites.is_bound` / `all_bound` — "did this assembly bind a provider?",
  the question a dual-plane lineage asks before building its tenant plane. Never
  raises for an unbound prerequisite; still raises for an unregistered name,
  because returning False for a typo would silently skip a plane.
- `resolve_depends_on(names, *, optional=…)` — a bound optional prerequisite
  contributes a real ordering edge exactly like a required one; an unbound one
  contributes nothing.
- `NamespaceRegistry.expected_tables` / `tenant_plane_requires` /
  `tenant_plane_installed` — what should ACTUALLY exist here, as opposed to what
  the manifest declares.

### Changed

- The composed static gate requires bindings for `requires` only, and tolerates
  their absence for `tenant_requires` — while checking any tenant binding that
  IS present exactly as strictly as before.
- The live-catalog gate audits `expected_tables` rather than `declared_tables`.
  The two differ only for a dual-plane schema whose tenant prerequisites are
  unbound. `declared_tables` is unchanged and remains the full ownership claim:
  who owns a table name does not vary per assembly, only what got built does.

Nothing about a BUILT plane changes. A tenant table still carries
`tenant_id NOT NULL`, composite identity and FORCEd RLS; a platform table is
still REVOKEd from the tenant role.

## 0.1.0a59 — 2026-08-14

Allocates one namespace. No behaviour changes, and nothing existing moves.

### Added

- `APPROVALS_MIGRATION_OWNER` in `MIGRATION_OWNER_LEDGER`: schema
  `mod_approvals`, migration prefix `ap`, branch label `approvals`. The ninth
  allocated installable module, and the record that makes `dotmac-approvals
  0.1.0a1` registrable — `NamespaceRegistry.from_manifests` raises
  `UnallocatedNamespaceError` against any earlier kernel, so the module's floor
  is this release (ADR-0026).

An allocation is not a facility. This release adds no kernel primitive and
nothing consumes the row but the module it names — the same reasoning ADR-0021
§ 7 recorded for `mod_appdir`. Unlike the reservation ADR-0026 § 8 describes as
withdrawn, this row arrives in the same change as the manifest, migration and
dossier that use it.

## 0.1.0a58 — 2026-08-14

Allocates `mod_intg` to `dotmac-integration`, the connector control-plane module
(ADR-0024 §§ 6-7).

### Added

- `INTEGRATION_MIGRATION_OWNER` in `dotmac_kernel.namespaces` — schema
  `mod_intg`, revision prefix `ig`, branch label `integration`.

The first allocation for a module that is PLATFORM-PLANE ONLY: it declares
`platform_tables` with an empty tenant `tables` tuple (ADR-0023). A connector
installation and its delivery evidence are control-plane facts; no product
queries them and none belongs to a tenant. Renumbered off a56, which the
upstream train had already published for logical cross-lineage ordering.

A ledger row adds no behaviour — it is the checked-in allocation record that
makes "globally unique" enforceable across repositories, and nothing consumes it
but the module it names.

## 0.1.0a57 — 2026-08-14

Corrects the live-catalog gate for a PLATFORM-ONLY module schema (ADR-0023).

### Fixed

- Schema `USAGE` is now required of the role that must REACH the tables, and
  only of that role: the tenant role when the schema holds tenant-plane tables,
  the online platform role when it holds platform-plane ones, both when it holds
  both.

The tenant-role check was unconditional, which made the contract
self-contradictory on a platform-only schema: `app_user` was required to hold
`USAGE` on a schema in which it is separately required to hold no privilege on
any table. The first such module grants `USAGE` to the platform roles alone —
correctly — and the audit failed a schema that was right. Granting `app_user`
`USAGE` to satisfy the old check would have been worse than the false positive:
pointless reachability on a schema the tenant role must never read.

Found by the first real-Postgres run of a platform-only module. A synthetic
snapshot could not show it, because the contradiction only appears when both
halves of the contract meet one live schema.

### Unchanged

Every table-privilege, RLS and cross-plane foreign-key check is untouched, with
a canary asserting a platform table that breaks a prohibition still fails. A
tenant-only module — every module shipped before ADR-0023 — is audited exactly
as before.

Failure messages now name the role AND the plane, so a violation says which
half of the contract was missed.

## 0.1.0a56 — 2026-08-13

Cross-lineage migration ordering becomes LOGICAL. A module declares the database
EFFECTS it needs; the assembly binds them to the revisions that supply them.

### Added

- `dotmac_kernel.prerequisites` — the vocabulary (`tenant_scope_catalog.v1`,
  `module_database_roles.v1`), an OPEN registry per ADR-0008, the per-assembly
  `PrerequisiteBinding`, and `resolve_depends_on`. Pure, no I/O.
- `dotmac_kernel.migrations.verify` — `require_prerequisites` proves a binding
  against the live catalog before any DDL, so a STAMPED provider fails.
  `register_verifier` keeps enforcement open to product-owned prerequisites.
- `MigrationOwner.provides` and `ModuleManifest.requires`, the two declaration
  sites. Kernel `0001` declares both shipped effects.
- The composed gate rejects a module naming a foreign revision, an unbound
  requirement, an unknown or mismatched provider lineage, a binding to an
  uncomposed revision, and migration/manifest drift.

### Changed

- **A module lineage may no longer author a cross-lineage `depends_on`.** That
  edge is true only in the assembly that wrote it: `dotmac-files` naming
  `0001_initial_tenant_schema` made stored bytes un-installable in ERP, which
  hosts `public.tenants` in its own lineage and can never run kernel `0001`.
  Host owners (`kernel`, `assembly`) keep literal edges. See the ADR-0006 D1
  amendment; a blocked-adopter exception under ADR-0017.

## 0.1.0a55 — 2026-08-13

Allocates one namespace. No behaviour changes, and nothing existing moves.

### Added

- `IMPORTS_MIGRATION_OWNER` in `MIGRATION_OWNER_LEDGER`: schema `mod_imports`,
  migration prefix `im`, branch label `imports`. This is the seventh allocated
  installable module and the record that makes `dotmac-imports 0.1.0a1`
  registrable — `NamespaceRegistry.from_manifests` raises
  `UnallocatedNamespaceError` against any earlier kernel, so the module's floor
  is this release (ADR-0025).

An allocation is not a facility. This release adds no kernel primitive and
nothing consumes the row but the module it names, which is why it is compatible
with ADR-0017's moratorium where new kernel behaviour would not be — the same
reasoning ADR-0021 § 7 recorded for `mod_appdir`.

## 0.1.0a53 — 2026-08-13

Teaches the module contract that a capability can have TWO persistence planes
(ADR-0023). Demand-pulled: `dotmac-ticketing`'s vendor-control-plane adoption is
blocked today because a platform-only assembly cannot operate tenant-scoped
tables, and before this the live-catalog gate required RLS on every table in a
module schema — so a dual-plane module could not compose at all.

### Added

- `ModuleManifest.platform_tables` — the control-plane tables a module owns in
  its schema, held to the PLATFORM contract instead of the tenant one. Declared,
  never inferred from a missing `tenant_id`: a tenant table that merely forgot
  its column would otherwise reclassify itself and lose isolation silently.
- `NamespaceRegistry.declared_platform_tables(schema)`. `declared_tables` stays
  the full ownership set (both planes) that the gate checks in both directions.
- `dotmac_kernel.migrations.catalog` now audits platform tables against their
  own contract:
  - no `tenant_id`;
  - **no RLS at all** — not merely no policy. ENABLEd-with-no-policy is the
    worse failure and the one that reads as protected: it denies every row to
    the control plane rather than erroring;
  - **REVOKEd from the tenant application role** across **all seven** table
    privileges (SELECT/INSERT/UPDATE/DELETE/TRUNCATE/REFERENCES/TRIGGER) *and*
    their column-level forms via `has_any_column_privilege`. A DML-only check
    passed a table `app_user` could still TRUNCATE, or read through a
    column-level grant;
  - **reachable by `DEFAULT_PLATFORM_ROLE`** (`platform_api`) — the role needs
    schema `USAGE` and at least one row DML privilege on every platform table;
    `REFERENCES`, `TRIGGER` or `TRUNCATE` alone does not make a request path
    usable. A declared plane nobody can reach is a violation, not a safe one.
- The gate additionally refuses a foreign key crossing the two planes **whose
  source table is in the audited schema**. A product-owned link table in
  another schema is outside `FOREIGN_KEYS_SQL`'s reach and is therefore
  unmonitored rather than exempt; per-plane link helpers are what cover it.
- `ROLE_TABLE_PRIVILEGES_SQL`, `TABLE_PRIVILEGES`, `DEFAULT_PLATFORM_ROLE`, and
  `TableFacts.app_role_privileges` / `.platform_role_privileges` /
  `SchemaSnapshot.platform_role_has_usage` / `.platform_tables` to carry the
  new facts.

### Rejected, and enforced as rejected

Nullable `tenant_id`, a sentinel tenant, and a polymorphic scope column. A table
declared in both planes is refused at manifest construction and again in the
registry.

### Compatibility

Additive. A module that declares no `platform_tables` — every module shipped
before this — is audited exactly as it was, and there is a test pinning that.

## 0.1.0a54 — 2026-08-13

Allocates `mod_files` to the optional `dotmac-files` module (ADR-0022).

### Added

- `FILES_MIGRATION_OWNER` in `dotmac_kernel.namespaces`, with schema
  `mod_files`, revision prefix `fi`, and branch label `files` in
  `MIGRATION_OWNER_LEDGER`.

This is a namespace allocation, not an object-storage kernel facility. The
provider, validation, metadata and reconciliation behaviour lives in the
optional module. `0.1.0a47` remains allocated to the in-flight monetary
coverage work; this change does not reuse it.

## 0.1.0a52 — 2026-08-13

No Python API or template-context change.

### Changed

- The packaged tenant login, admin layout, sidebar, topbar and base toast
  surface now author colour against `dotmac-ui` semantic custom properties.
  Products linking the design system receive light/dark and runtime-brand
  changes through one cascade rather than hardcoded Tailwind palette branches.

## 0.1.0a51 — 2026-08-13

No Python API change.

### Changed

- The packaged branding editor now describes its live contract accurately:
  tenants may override token colours, but cannot submit custom CSS. The stale
  introduction survived the `custom_css` retirement even though the field,
  sanitizer and render path were already gone in 0.1.0a47.

## 0.1.0a50 — 2026-08-13

Publishes the demand-pulled product-manifest contract that unblocks the Vendor
Control Plane's Entitlement Allocation adoption (ADR-0017 amendment,
2026-08-13).

### Added

- `ProductManifestSnapshot.from_assembly`: validates the assembly's installed
  module set, builds the one kernel-owned capability catalogue, and emits the
  stable product code, caller-supplied product release version and canonical
  sorted capability codes.
- Canonical UTF-8 JSON bytes and a standard `sha256:` document digest suitable
  for a `dotmac-release-catalog` attestation. Parsing refuses alternate JSON
  spellings, unknown fields, unordered/duplicate codes and digest mismatch
  rather than repairing an unverified document.
- `require_capability`, the narrow verified-snapshot read used by a
  product-qualified catalogue adapter.

This is a pure import-safe contract. It adds no product registry, persistence,
network client, release selector or product declarations; those remain in each
product assembly. `a47` is the released branding retirement; `a48` and `a49`
are assigned to the active files/dual-plane module train, so this branch takes
`a50`.

## 0.1.0a47 — 2026-08-13

**BREAKING.** Removes a published symbol.

### Removed
- **`dotmac_kernel.branding.sanitize_branding_css`.** It existed to scrub
  tenant-supplied `custom_css` before that value was rendered `| safe` into a
  `<style>` block. Both the field and the sanitizer are retired (ADR-0006 D8): a
  denylist is the wrong shape for CSS, because it must enumerate every dangerous
  construct while an attacker needs one it missed. There is no replacement and
  none is wanted — brand colour is expressed through the allowlisted token
  fields.

  A consumer still importing it should delete the call: any value it would have
  sanitized is no longer accepted, and any value already stored is inert.

### Added
- `RETIRED_BRAND_KEYS` and `reject_retired_brand_keys(value)`. The latter is a
  WRITE-time rule, called from a product's single settings write path. It is
  deliberately **not** a `SettingSpec.validator`: a validator also runs on the
  READ path, so rejecting a legacy row there would resolve the whole
  `ui_branding` value to its default and silently blank the tenant's name,
  tagline and colours.

### Changed
- `load_branding` no longer merges `custom_css`; the key left
  `_KNOWN_BRAND_KEYS`, so a legacy stored value is inert and unreachable from
  any template. The stored bytes are NOT erased and stay readable through the
  generic settings surface for inventory.

## 0.1.0a46 — 2026-08-12

Allocates `mod_appdir` to `dotmac-application-directory` (ADR-0021).

### Added

- `APPLICATION_DIRECTORY_MIGRATION_OWNER` in `dotmac_kernel.namespaces`, and its
  row in `MIGRATION_OWNER_LEDGER`: schema `mod_appdir`, revision prefix `ad`,
  branch label `application_directory`. The third allocated installable module,
  and the first allocated for an assembly other than this repository's — its
  intended adopter is the Tenant Workspace, which is a local scaffold and not
  yet a consumer.

### Why this is not a moratorium breach

ADR-0017 §2 stops new kernel FACILITIES. A ledger row adds no behaviour: it is
the checked-in allocation record that makes "globally unique" enforceable across
repositories, and nothing consumes it but the module it names. This is the same
change `dotmac-ticketing` made after ADR-0017 was accepted.

The same programme's three application contracts deliberately did **not** take
this route. ADR-0021 §7 records why: the moratorium's demand-pulled exception
requires a live product blocked today, and two greenfield consumers arriving
together is not that test. `ApplicationDescriptor` therefore ships inside
`dotmac-application-directory` as its permanent owner, not as module code
awaiting promotion — and the signed-envelope mechanism the access slice would
have needed stays unextracted, which is why that slice is deferred rather than
built on a wrong wire format (ADR-0021 §6).

### Version note

`0.1.0a42` is taken by the in-flight audit-actor change on another branch; this
release took `a46` rather than race it.

## 0.1.0a45 — 2026-08-12

Allocates `mod_ealloc` for `dotmac-entitlement-allocation`, the fourth
installable module and the second vendor-side one.

`ENTITLEMENT_ALLOCATION_MIGRATION_OWNER` (`entitlement_allocation` / `ealloc` /
`ea` / `entitlement_allocation`) joins `MIGRATION_OWNER_LEDGER`, in the same
change as the module's manifest as the allocation rule requires.

No behaviour change. Note what did NOT move: the module's
`CapabilityCatalogueReader` port stays in the MODULE, not here. Adding it to the
kernel would be a new kernel facility, and ADR-0017's moratorium holds until the
kernel lineage runs in a production product database.

## 0.1.0a44 — 2026-08-12

Allocates `mod_rel` for `dotmac-release-catalog`, the third installable module
and the first whose tables are PLATFORM CATALOG rather than tenant-scoped.

`RELEASE_CATALOG_MIGRATION_OWNER` (`release_catalog` / `rel` / `rl` /
`release_catalog`) joins `MIGRATION_OWNER_LEDGER`. Adding a row is an
allocation, so it lands in the same change as the module's manifest and gets a
kernel release — the ledger is what makes "globally unique across Dotmac repos"
true, and a module cannot be registered by a kernel that predates its row
(`NamespaceRegistry.from_manifests` raises `UnallocatedNamespaceError`).

No behaviour change. Nothing else in the kernel's surface moved.

## 0.1.0a42 — 2026-08-12

Gives the audit trail its real actor. `actor_party_id` was the only actor
identity, and production says that was the wrong shape: across ERP and Sub,
**93–98% of audit rows have a non-party actor** — a scheduled job, a service
principal, an API key — so the column was NULL for almost every row it was meant
to identify. ERP had independently built the polymorphic pair, making this a
two-product contract rather than one product's accommodation.

### Added
- **`(actor_type, actor_id)` is the canonical forensic actor**, with
  `actor_label` as a write-time display snapshot that carries no authority and
  `actor_party_id` demoted to optional accountability enrichment. `ACTOR_TYPES`
  declares the four kernel-owned semantic kinds (`system`, `user`, `api_key`,
  `service`) as a closed Python constant over a `String` column. Actor kinds are
  not module-owned vocabulary, so ADR-0008 does not call for a declaration
  registry; plain string storage keeps a future versioned contract addition
  from requiring PostgreSQL enum surgery in every product database.
- **Request forensics as first-class columns**: `request_id`, `status_code`,
  `is_success`, `ip_address`, `user_agent`. All nullable — `status_code`
  included, because a reconciler or internal transition has no HTTP status and
  `NOT NULL` would force it to invent a meaningless `200`, which destroys the
  field as a filter.
- **`occurred_at`** — domain event time, caller-supplyable, distinct from
  `created_at` (persistence time, server-assigned). They are not aliases: a
  reconstruction or scheduled effect carries a time that is not its insertion
  time. Ordinary new events receive `now()` from the database; the default is
  declared in both migration and ORM metadata.
- `resolve_audit_actor`, `MissingAuditActorError`, `UnknownAuditActorTypeError`.

### Changed
- `write_audit_event` accepts the actor pair and the forensic fields.
  `actor_party_id` is now optional. **Supplying no actor at all raises** rather
  than defaulting to `system`: recording a caller defect as a genuine system
  action would be indistinguishable from one, forever.
- `system` alone may omit `actor_id`. `user`, `service`, and `api_key` require a
  non-empty stable identifier; a `user` accompanied by `actor_party_id` may
  derive that Party UUID as its identifier.

### Compatibility
- **Released `dotmac-template-studio` is unaffected.** It calls
  `write_audit_event` with only `actor_party_id` (nine call sites), so a party
  with no kind derives `actor_type="user"` and uses the party id as the
  principal identifier. This derivation is **temporary** and retires when those
  callers pass the pair.
- No actor column in this tenant `audit_events` migration gained a foreign key:
  the row must stay readable after its actor is deleted. The separate,
  pre-existing platform audit contract is outside this slice.
- Migration `0023_audit_actor_and_forensics` is additive and **backfills
  nothing**. Historical rows keep `actor_type IS NULL`, because their actor kind
  was never recorded and inventing it is the failure the write side refuses.
  `occurred_at` gets its default in a second `ALTER` deliberately —
  `ADD COLUMN ... DEFAULT now()` evaluates `now()` once at DDL time and stores
  it as the missing-value, stamping every historical row with the migration's
  timestamp.

## 0.1.0a41 — 2026-08-12

Adopts the Party archetype's vocabulary (ADR-0019). The kernel's RBAC grant was
called `party_roles`/`PartyRole` — the archetype's name for a concurrent,
temporal business capacity (customer, reseller, staff), which is how Sub already
uses it. The kernel held the right name on the wrong table.

### Changed — BREAKING
- **`PartyRole` → `PartyRoleGrant`, `party_roles` → `party_role_grants`.**
  Migration `0022_party_role_grants` renames the table with its three
  constraints, three indexes and RLS policy in one revision. Rows, grants and
  foreign keys are preserved — this is `ALTER TABLE ... RENAME`, not a rebuild.
- **No compatibility alias**, deliberately: an alias would preserve exactly the
  ambiguity the rename removes. Consumers update the import when they next move
  their pin. `dotmac_kernel.models.PartyRole` no longer exists.

### Migration notes
- `0022` refuses to run when both `party_roles` and `party_role_grants` exist,
  rather than guessing which holds the authoritative grants — the case that
  matters for a product carrying its own archetype-shaped `party_roles`.
- It is a no-op when the kernel's grant table was never present, so a product
  adopting the lineage without it is unaffected.
- `docs/adr/0019-party-identity-follows-the-archetype.md` records the reasoning
  and supersedes the opposite recommendation in
  `docs/inventories/party-module-sources.md`.

## 0.1.0a40 — 2026-08-11

An adoption-demanded database invariant fix. Sub's S7 migration rehearsal found
that raw SQL could create a `domain_settings` row with
`scope_kind='tenant'` and `tenant_id IS NULL`: stored, but unreachable by the
resolver.

### Fixed
- **Coherent database default.** `scope_kind` now defaults to `platform` at the
  database boundary, matching nullable `tenant_id`. ORM writes keep the
  context-aware default and still derive tenant scope when a tenant is named.
- **Database enforcement.** Migration `0021_setting_scope_alignment` repairs
  the exact tenant/NULL shape created by the old default, refuses ambiguous
  rows, and adds `ck_domain_settings_scope_alignment`.
- **Product adoption.** If a product already carries the exact CHECK and
  platform default (Sub migration 514), migration 0021 verifies and adopts the
  existing invariant. Its ownership marker makes downgrade preserve the
  product-owned predecessor instead of deleting it.

## 0.1.0a39 — 2026-08-11

Namespace allocation for the second installable module. Additive; no behaviour
change to any existing surface.

### Added
- `TICKETING_MIGRATION_OWNER` in `MIGRATION_OWNER_LEDGER` — schema `mod_tkt`,
  revision prefix `tk`, branch label `ticketing`. Allocated for
  `dotmac-ticketing`, whose manifest lands in the same change as the allocation
  rule requires. Without this row `NamespaceRegistry.from_manifests` refuses the
  module at boot, which is why the module's kernel floor is this release.

## 0.1.0a38 — 2026-08-11

Academy's assembly adoption closes two composition gaps. Additive; no migration.

### Fixed
- Permission and capability declaration validation now expands FastAPI 0.140's
  lazy included-router contexts. Included product routes can no longer bypass
  the boot-time walker simply because they are not materialized as `APIRoute`
  objects in `app.routes`. The wheel-consumer gate pins FastAPI 0.140.13 and
  proves both undeclared guard types still fail closed; the existing floor gate
  continues to cover FastAPI 0.111.

### Added
- **Explicit product surface control.**
  `ProductAssemblySpec.platform_surface_enabled=False` omits both kernel
  platform routers without a product deleting already-mounted FastAPI routes.
- **Product startup lifecycle.** `startup_checks` declares product validation
  with the kernel's warning-in-development/fatal-in-production semantics;
  ordered sync or async `startup_hooks` run inside the FastAPI lifespan and
  fail startup if initialization is incomplete.
- **`ProductSecurityPolicy`.** A product can declare a default CSP plus COOP
  and CORP values while the kernel remains the single security-header writer.
  The environment CSP still wins over the product default, and policy values
  reject newline/header injection at assembly construction.

## 0.1.0a37 — 2026-08-11

Review hardening for consent and provider delivery. This amends the unpublished
kernel migration `0020` before its first product cutover.

### Fixed
- Provider callback idempotency is now
  `(tenant_id, provider, provider_message_id, status)`, preserving real
  `accepted` → `delivered`/`bounced` transitions while deduplicating repeated
  copies of one status. Concurrent duplicates converge through a savepoint
  instead of leaking `IntegrityError` or rolling back tenant context.
- Consent canonicalises channel identity as well as the address, so spelling a
  channel as `Email` cannot bypass an `email` suppression. Concurrent duplicate
  suppressions likewise converge on the canonical row.
- Every outbound message now carries a required stable `dispatch_id`. A
  committed receipt short-circuits an outbox settlement retry before the
  provider is called again, a request fingerprint rejects reuse for different
  content, and adapters can forward `message.idempotency_key` to providers that
  support idempotent requests.
- `OutboundMessage.category` is now required and rejects blank values, closing
  the path where an omitted category silently defaulted to transactional and
  bypassed a marketing suppression.

### Breaking
- Construct `OutboundMessage` with both `dispatch_id=<UUID>` and a non-empty
  `category`. The product/outbox creates the dispatch id once and reuses it on
  every attempt.

## 0.1.0a36 — 2026-08-10

The provider seam and the channel-policy reader (ADR-0006 § 5c/5d). Additive; no
migration.

### Added
- **`dotmac_kernel.delivery_providers`** — a `DeliveryProvider` Protocol, an
  `OutboundMessage`/`ProviderResult` pair, and `send()`, the ONE send path.
  `send` asks consent first and returns `Suppressed` **without calling the
  provider** — no network request, no cost, no receipt to reconcile — then
  records the receipt, which closes the bounce→consent loop.

  Routing every send through one function is what makes "ask consent first"
  structural rather than a convention. Sub's history is what a convention buys:
  marketing eligibility lived inside the campaign segment filter, so the answer
  depended on who was asking.

  The kernel ships the Protocol and **no client** — SMTP, Twilio and Meta Cloud
  API are product dependencies, mirroring ADR-0009's `SecretSource` seam.

- **`dotmac_kernel.channel_policy`** — `make_spec()` builds the `SettingSpec` a
  product registers in a domain it owns, `validate_policy_document` is its
  write-time validator, and `resolve_channels()` reads it: event → category →
  default → the caller's fallback.

  **No table and no migration.** The channel-policy dossier found this § 5c owner
  dissolves into the settings facility the kernel already has; what was missing
  was a typed reader. Sub's legacy per-event shadow setting is deliberately not
  ported.

  A malformed stored document degrades to the caller's fallback on READ, because
  resolution happens on the send path and one operator's typo must not become a
  total delivery outage. The loud failure is on WRITE, where the operator is
  present to see it.

## 0.1.0a35 — 2026-08-10

Delivery receipts, and the loop that keeps the consent ledger honest (ADR-0006
§ 5c). Additive; carries kernel migration `0020`.

### Added
- **`dotmac_kernel.delivery`** and **`delivery_models`** —
  `communication_deliveries` records what the PROVIDER said about an outbound
  message (its id, verdict, response code, when), and `record_receipt` is the
  only writer.
- **The bounce→consent feedback loop.** A `bounced` or `complaint` receipt
  suppresses the address with scope `all`, in the SAME transaction as the
  receipt. **This loop exists in neither product**: verified in `dotmac_sub` at
  `5d6f115b7`, `DeliveryStatus.bounced` is declared and never assigned,
  `SuppressionReason.bounce`/`.complaint` have zero call sites, and the campaign
  unsubscribe link is the only writer of a suppression anywhere. Sub's ledger is
  unsubscribe-only in practice, so the `all` scope that protects transactional
  delivery is never populated by anything automated. A consent ledger nothing
  writes to answers "yes, send" forever.
- **Idempotent provider callbacks.** A partial unique index on
  `(tenant_id, provider, provider_message_id) WHERE provider_message_id IS NOT
  NULL` makes an at-least-once webhook safe to redeliver, while still allowing
  receipts for synchronous failures that never got an id.

### Deliberately NOT added
- **A queue.** Sub's `Notification` table is `dotmac_kernel.messaging`'s
  `OutboxEvent` built a second time — status/attempts/backoff/lease-reclaim/
  dead-letter all appear twice. Porting it would install the duplicate
  permanently; ADR-0014 already says non-transactional effects belong in the
  outbox. Evidence: `docs/inventories/delivery-outbox-sources.md`.
- **Provider clients.** SMTP, Twilio and Meta Cloud API clients are product
  dependencies, as ADR-0009 ships a `SecretSource` seam and no store client.

### Note for adapter authors
Only `bounced` and `complaint` suppress. A SOFT bounce — mailbox full,
greylisted — must be recorded as `failed`, never `bounced`, or a full inbox
permanently stops that customer's invoices. The kernel cannot classify that
("5.1.1 user unknown" is permanent, "4.2.2 mailbox full" is not, and every
provider spells them differently), so the adapter classifies and this module acts
on the classification.

## 0.1.0a34 — 2026-08-10

The do-not-contact ledger gets one owner (ADR-0006 § 5c). Additive; carries
kernel migration `0019`.

### Added
- **`dotmac_kernel.consent`** — the one service that answers *may we send
  `<category>` to `<address>` on `<channel>`?*, and
  **`dotmac_kernel.consent_models`** with the tenant-scoped
  `communication_suppressions` table behind it. Ported from
  `dotmac_sub:app/services/communication_eligibility.py`, the fleet's only
  qualifying implementation, with its 18 behaviour tests
  (`tests/unit/test_consent.py`). ERP has no consent implementation at all while
  sending invoices and offer letters by email — evidence in
  `docs/inventories/consent-suppression-sources.md`.

  The rule that carries: **an unsubscribe is a refusal of marketing, not
  permission to stop sending someone their invoice.** A suppression is scoped
  `marketing` or `all`; only bounces, complaints and erasure set `all`. An
  unknown category is treated as TRANSACTIONAL, because the failure mode of that
  default is an unwanted promo and the failure mode of the opposite default is
  an unsent invoice.

  Suppression escalates (`marketing` → `all`) and never de-escalates, so a hard
  bounce cannot be downgraded by a later unsubscribe click.
  `unsuppress_marketing` refuses to clear an `all`-scoped row, so campaign
  administration is not authority to lift a bounce.

- **`register_marketing_categories()` / `register_numeric_channels()`** — the
  product declares its vocabulary, the kernel owns the rule (ADR-0008). Sub's
  hardcoded `{"marketing", "campaign", "promotion"}` is a product's words; a
  deployment that declares nothing gets a ledger where only `all` bites, which
  is the safe direction.

- **Migration `0019_communication_consent`** — `tenant_id NOT NULL`, a composite
  unique including it, RLS ENABLEd and FORCEd, an isolation policy and the
  online-role grants, all in the one migration. Sub's source table has none of
  this (it is single-tenant); a consent ledger is the worst table to leak, since
  a cross-tenant read exposes who complained and a cross-tenant write can
  silence another tenant's invoices. Proven in `tests/test_consent_isolation.py`.

### Deliberately not ported
Sub's four `*_committed` wrappers (`suppress_committed` and siblings) call
`db.commit()`. `dotmac_kernel.db` is the one transaction authority, and a service
that manages its own transaction cannot compose into a caller's unit of work.

## 0.1.0a33 — 2026-08-10

At-most-once execution gets one owner (ADR-0014). **Breaking** (alpha window)
and carries kernel migration `0018`.

### Added
- **`dotmac_kernel.idempotency`** — `execute_once` / `execute_once_platform` run
  an effect at most once per `(tenant_id, scope, key)` and replay the recorded
  result otherwise. `fingerprint_of(payload)` builds the stable request digest;
  a key replayed with a DIFFERENT fingerprint raises `IdempotencyConflict` (a
  `ConflictError`, so existing HTTP mapping gives 409) instead of silently
  returning someone else's result. `IdempotentOutcome.replayed` lets a caller
  tell a replay from a first execution. `purge_expired` applies retention.
- **`dotmac_kernel.idempotency_models`** — `IdempotencyRecord`,
  `PlatformIdempotencyRecord`, `IdempotencyStatus`, `INBOX_SCOPE`.
- **`dotmac_kernel.deps.idempotency_key`** — the `Idempotency-Key` header
  dependency. Optional by design: which routes REQUIRE a key is the product's
  decision; the kernel owns the header's spelling and its length limit.

### Changed — BREAKING
- `InboxRecord` → `IdempotencyRecord`, `PlatformInboxRecord` →
  `PlatformIdempotencyRecord`, and both moved from `dotmac_kernel.messaging
  .models` to `dotmac_kernel.idempotency_models`. Tables renamed
  (`inbox_records` → `idempotency_records`, `platform_inbox_records` →
  `platform_idempotency_records`), columns renamed (`command_id` → `key`,
  `command_type` → `operation`), columns added (`scope`, `fingerprint`,
  `expires_at`), recorded status `'processed'` → `'executed'`.
- `messaging.process_once` / `process_once_platform` / `ProcessOutcome` keep
  their exact signatures and behaviour — they are now thin adapters over
  `idempotency`, writing `scope="inbox"`. Consumers of those functions need no
  source change; a consumer importing the RECORD MODELS does.

### Migration
- `0018_idempotency_one_owner` — RENAMEs both ledgers rather than
  create-and-copy, so no dedup marker is lost in the window (a lost marker means
  a processed command re-executing). Backfills `scope='inbox'`, widens the
  tenant unique to `(tenant_id, scope, key)`, and re-points the RLS policy,
  FK and index names.

### Why
Six idempotency mechanisms existed across the fleet
(`docs/inventories/idempotency-sources.md`): Sub's shared ledger overloads one
untyped column with three incompatible meanings across 26 hand-rolled call
sites; ERP reserves a placeholder BEFORE the effect, so a died request is
replayed as "in progress" for 24h with no recovery path; Sub's task retry key
embeds a timestamp, making the retry itself non-idempotent. The kernel already
had the correct primitive and had filed it under "inbox", where nobody found it.

## 0.1.0a32 — 2026-08-10

Two things an assembly could not get from the public surface. No migration; the
new setting defaults to the existing behaviour.

### Added
- **`resolver_session()`** — an UNSCOPED session on the main engine, for
  deciding which tenant to scope to. The one legitimate reason to run without a
  scope, and the one thing the surface had no name for: this package's own
  `TenantResolverMiddleware` reached for `SessionLocal` while the public-surface
  test forbade consumers the same import. That is not a rule with an exception,
  it is a missing primitive.

  Read-only by construction (always rolls back, never commits). It RESETs the
  tenant setting before yielding: a scope inherited from a pooled connection
  would filter the resolver's own lookup, and because RLS fails closed the
  symptom would be a valid host resolving to no tenant.

- **`TENANCY=single`**, enforced at startup. ADR-0003 makes a dedicated
  one-tenant deployment per ISP the safe default, and nothing enforced it: a
  deployment that acquired rows for a second tenant — restored backup, migration
  rehearsal, a shared database someone meant to split — would serve them to
  anyone who knew the host, with no error state, because the host resolved fine.

  Under `single` the lifespan asserts exactly one tenant row exists and binds to
  it; two rows, or none, is a startup failure (fatal in production, a warning
  elsewhere, matching the existing config checks). An unreachable database is
  not a tenancy verdict and returns no error.

- **`dotmac_kernel.tenancy`** — the binding that check produces, read by the
  resolver to refuse a tenant created *after* startup.

### Two decisions worth stating

**The deployment declares the mode, not the identity.** `TENANCY=single` says
one tenant lives here; it does not name which. The tenant is already a row, and
naming it in configuration would be a second source of truth that can drift —
with a typo taking the deployment down for no reason. The binding is discovered
from the database, so it cannot disagree with it.

**The assertion belongs at startup, not per request.** Refusing a wrong host is
a symptom-level control that fires only if somebody tries. Refusing to boot with
two tenant rows catches the hazard itself, at deploy time. The per-request gate
is the second half only.

`multi` remains the default: safe-by-default would be `single`, but flipping it
would change every existing deployment at once. Declare it explicitly first.

### Why now

`dotmac_academy_app` had implemented the lockdown privately, which is the only
reason it was noticed — and it was why adopting the kernel's middleware would
have been a downgrade. That generalises: **a shared component must be a superset
of what it replaces, or adoption silently removes a control.** The assembly's
tests cannot catch it, because they do not know the kernel exists.

## 0.1.0a31 — 2026-08-10

Widen the FastAPI ceiling so a consumer on a newer web stack can install the
kernel at all. No migration, no API change.

### Changed
- **`fastapi` moves from `>=0.111,<0.116` to `>=0.111,<0.141`.** The ceiling was
  set when every assembly sat on 0.111. `dotmac_academy_app` is on 0.140, and
  resolution failed outright — a kernel that cannot be installed beside a
  consumer is not a shared kernel, whatever its API looks like.

  The floor stays 0.111 because erp and sub pin it exactly. Both ends of the
  range are exercised: `kernel-floors` installs the declared floor and proves it
  is real, and the main matrix resolves to the newest allowed.

### Why the ceiling was wrong

An upper bound is a claim about compatibility, and this one had become a claim
about the fleet's habits instead. Nothing in the kernel needed `<0.116`; it was
where everyone happened to be. That is the kind of constraint that silently
decides who is allowed to adopt the platform.

## 0.1.0a30 — 2026-08-10

`tenant_session_by_slug`. No migration, no breaking change.

### Added
- **`tenant_session_by_slug(slug)`** — yields `(db, tenant)`. Every assembly's
  CLI needs the same two steps: look a tenant up by the slug an operator typed,
  then act as that tenant. Each one solving it privately means each one reaching
  for `SessionLocal`, which the public-surface test forbids — so the kernel owes
  them the entry point.

  The lookup and the scope share one session deliberately: `tenants` is not
  tenant-scoped, so the pre-scope query is legal, the returned `Tenant` is still
  attached when the caller gets it, and no second connection is taken to resolve
  a name. It raises `NotFoundError` rather than yielding `None`, because a CLI
  handed a `None` tends to carry on and print an empty report.

### Why now

That "legal unscoped lookup" is the trap. `dotmac_academy_app` resolved a tenant
by slug, forgot the scope, and got a working query followed by silence — its
`audit-banks` printed `TOTAL 0 0` against 333 banks. The lookup succeeding is
precisely what made the omission invisible, so the fix is to stop asking callers
to remember the second step at all.

## 0.1.0a29 — 2026-08-10

Fixes a defect in `tenant_session` as shipped in 0.1.0a28. No migration.

### Fixed
- **The tenant scope now survives a commit inside `tenant_session`.** It was
  applied with `SET LOCAL`, which is transaction-scoped, so the first
  `db.commit()` inside the block discarded it. `expire_on_commit` then reloads
  attributes on the next statement, that statement runs unscoped, RLS fails
  closed, and a row the session itself just wrote comes back as
  `ObjectDeletedError`. Every intended caller — a CLI loop, a worker draining a
  queue — commits more than once, so the boundary failed precisely for the
  callers it was added for.

  `set_tenant` takes `transaction_local` (default `True`). The two values are
  not interchangeable: `get_db` needs `True`, because its session is pooled and
  a scope outliving the transaction would be inherited by the next request to
  borrow that connection. `tenant_session` needs `False`, and now issues
  `RESET app.current_tenant` before returning the connection to the pool — a
  session-level setting that survived would be the very cross-tenant leak
  `SET LOCAL` exists to prevent. The reset never masks the caller's exception.

### Why it was missed

`dotmac_academy_app` found it within minutes of running `load-banks` against
production against the equivalent fix in its own fork. The 0.1.0a28 tests
asserted the scope was applied and did not widen; none of them committed. A
boundary's contract includes how long it lasts, and that is now pinned.

## 0.1.0a28 — 2026-08-09

A tenant-scoped session boundary for code outside the request cycle. No
migration, no breaking change.

### Added
- **`tenant_session(tenant_id)`** — the tenant-scoped sibling of
  `platform_session`, for CLI commands, jobs and workers that act as one tenant
  rather than as the platform. Applies the RLS scope before yielding, so there
  is no window in which a query can run unscoped, and commits or rolls back on
  the same owned-boundary contract as the other session helpers.
- **`set_tenant(db, tenant_id)`** — the one writer of `app.current_tenant`,
  split out of `get_db` so the scope has a name. `get_db` now calls it.

### Why

`platform_session` already existed for non-request platform work; there was no
equivalent for non-request *tenant* work, so callers reached for `SessionLocal`
directly — which the public-surface test forbids precisely because it skips the
scope. The failure is silent by construction: RLS fails **closed**, so an
unscoped session returns zero rows instead of raising, and a caller cannot
distinguish an empty tenant from an invisible one.

Found in `dotmac_academy_app`, which carries a fork of this module. Its
`audit-banks` command printed `TOTAL 0 0` — a clean estate — against a
production database holding 333 question banks and 3,210 questions for the
tenant it had been asked about. Its `load-banks` command was blind the same way
and had silently deployed nothing for 37 commits. Every assembly running CLI or
batch work through a bare `SessionLocal` has the same exposure.

## 0.1.0a27 — 2026-08-09

A `list` setting value type. No migration — `0.1.0a15` already replaced the
CHECK constraint that named types with one that names only the invariant, so a
new JSON-stored type needs no schema change.

### Added
- **`list` — an ordered JSON array.** `json` is an OBJECT type and stays one:
  its `to_storage` rejects anything that is not a `dict`, and a spec whose
  default is a list is refused at registration rather than resolving to a value
  its own type forbids. That left a sequence setting — audited HTTP methods,
  excluded path prefixes, preset amounts — with nowhere correct to live, so
  products encoded them as comma-separated strings each reader re-split.

  Widening `json` to accept arrays would have been the cheaper fix and the
  wrong one: a reader could no longer know whether to expect `.get(...)` or
  `[0]`, which is the ambiguity a value type exists to remove.

  A `tuple` is accepted and stored as an array, because declarations here are
  frozen dataclasses holding tuples. `str`, `bytes` and `set` are refused
  explicitly — the first two are sequences, so a coercing implementation would
  store `"abc"` as `["a", "b", "c"]`; a `set` is refused because order is part
  of the value. On read, a value stored as JSON text is still parsed, so a row
  written before this type existed does not degrade every reader to the
  default.

  This is a kernel built-in rather than a product registration on purpose. The
  value-type registry is open, so a product *could* declare its own `list` —
  and then a second product declares an incompatible one and the fleet's
  vocabulary forks, which is the failure ADR-0008 exists to prevent. A shape
  every product needs belongs to the kernel.

### Changed
- `json`'s `to_storage` now rejects a value the column cannot serialise,
  instead of letting the write fail at flush as a driver error naming a column.
  A value that was previously accepted here always failed a moment later.

## 0.1.0a26 — 2026-08-09

ADR-0013: a module declares the question, the deployment declares the answer.
No migration.

### Changed — BREAKING (API)
- **`ProductAssemblySpec.settings_overrides` becomes `setting_defaults`**, and
  its semantics are corrected with its name. It was documented as "applied on
  top of env/defaults" — i.e. winning over stored values, which is the defect
  ADR-0011 removed from `env_var`. Nothing read it, so both are fixed together.
  A profile default now LOSES to every stored row and WINS over the module's
  fallback:

      scope chain  ->  profile default  ->  spec fallback

### Added
- **Per-deployment setting defaults.** A module declares what a setting IS —
  type, constraints, `inherits`, `is_secret`, all properties of its reader. A
  deployment declares what its value should be when nothing else supplies one,
  because that varies by region, regime and topology and was otherwise
  hardcoded in module source where a deployment could not reach it.

  `dotmac_erp` shows the cost of having nowhere to put it: eight caller
  fallbacks in `auth_flow`, four disagreeing with their spec, three of those
  security properties (`refresh_cookie_secure`, `samesite`, `path`).

  Validated at startup — a default for a key no module declares is rejected (a
  profile supplies answers, it cannot invent questions), as is one its own spec
  rejects. Provenance reports `"profile"`.

- **`ProductAssemblySpec.tenancy`** — single- or multi-tenant, declared rather
  than inferred. **Nothing branches on it**; ADR-0003 forbids that. It makes the
  intent checkable (a `single` deployment growing a second tenant is a
  misconfiguration nothing currently notices) and answerable (ERP has six
  identifier settings that cannot be marked non-inheriting because nobody knows
  whether its rows are global or per-organisation).

## 0.1.0a25 — 2026-08-09

`stored_at` — what is persisted at one scope, for editors. No migration.

### Added
- **`stored_at(db, domain, key, *, scope)` returning `StoredSetting | None`.**
  An editor and a reader ask different questions, and the settings admin
  surface had only the reader's answer.

  Resolution walks the chain and degrades, which produces two bugs in any
  screen built on it. An inherited value shown in an edit box becomes an
  **accidental override** on save, with nothing on screen to warn the operator.
  And a stored value that fails its spec **degrades to the default** and
  reports `source="default"`, so the screen shows something healthy while the
  bad row persists — unshowable and therefore unfixable.

  `stored_at` never walks the chain: `None` means "no override here", which is
  what an editor must distinguish from "the inherited value happens to match".
  `raw` is the value as stored, uncoerced, so an operator can see and repair
  what the spec rejects — and `valid`/`error` say why it was rejected.

  **A secret never returns its stored value.** Returning a `StoredSetting` at
  all already answers the form's only question: whether a value is set.

  A row whose spec is gone (a retired setting, or a module no longer installed)
  is still returned, marked invalid — it is precisely the row an operator may
  want to delete, so hiding it would strand it.

### Changed
- Spec validation is extracted to one function used by both resolution and
  `stored_at`, so an admin screen and the resolver cannot disagree about
  whether a value is usable. Resolution behaviour is unchanged.

## 0.1.0a24 — 2026-08-09

A setting declares whether it inherits (ADR-0012). No migration.

### Added
- **`SettingSpec.inherits`** (default `True`). `False` reads the setting at the
  asked-for scope and nowhere else, so a less-specific row cannot answer for it.

  A fallback is the claim that a less-specific value is a valid answer. For a
  timezone or a threshold it is; for a value that IDENTIFIES something owned by
  one scope it is not — there is no "default GL account", and inheriting one
  means posting to another tenant's books.

  Found in `dotmac_erp`, which reads general-ledger account ids two ways:
  `fx_revaluation` hand-writes an organisation-only query to avoid exactly this,
  while `payment_service` reads a structurally identical account id through the
  resolver and inherits the fallback. Same data, opposite safety, decided by
  which author thought of it. ERP has eight such settings and guards one.

  Pairs with `required_at` to state "must be set here, no fallback, fail
  loudly". Honoured by both the single-key and bulk paths, and part of a spec's
  fingerprint, so two declarations differing only in this are a conflict.

### Unchanged
- The default preserves existing behaviour exactly; every current spec inherits.

## 0.1.0a23 — 2026-08-08

An adoption path for products that already have settings. No migration.

### Added
- **`dotmac_kernel.settings_shadow`** — run a product's own resolver and the
  kernel's side by side and record where they disagree, so a cutover is gated
  on evidence rather than confidence. ADR-0003 requires adapters, shadow tests
  and one-writer cutovers; for settings the kernel supplied none of it.

  `ShadowPhase` moves one way only — legacy served, then kernel served with the
  legacy still compared, then legacy no longer called. There is deliberately no
  "serve whichever is non-null" mode: that is a third answer belonging to
  neither system.

  `compare_one` / `sweep` / `sweep_scopes` never raise (a shadow phase that can
  crash a request is worse than the drift it looks for) and **never report a
  value** — only domain, key, scope and type names, because a settings table
  holds credentials and a divergence report is exactly what gets pasted into a
  ticket.

- **`ADOPTION.md`** — the five-phase recipe, the ADR-0009 decision that must
  come first, and the traps: platform-only sweeps prove nothing about tenant
  overrides, and representation differences (`Decimal("5")` vs `5`) are not
  drift and are not reported, because a report that cries wolf gets ignored.

## 0.1.0a22 — 2026-08-08

The settings read API is typed. No migration.

### Changed — BREAKING (typing)
- **`SettingSpec` is generic in the Python type its values resolve to** —
  `SettingSpec[int]`, with `default: T`. A spec whose default does not fit its
  parameter is now a type error at the declaration.
- **`resolve_value` returns `object`, not `Any`**; `resolve_many` returns
  `dict[str, object]`; `resolve_with_source` returns
  `tuple[object, SettingSource]`. These are the DYNAMIC path — keys chosen at
  runtime — so a caller must narrow. Nothing about resolution changed; only
  what the type checker will now insist you acknowledge.

  `Any` is not a weaker annotation, it is the absence of one, and it is
  contagious: a value typed `Any` silences checking in every expression it
  reaches. Removing it immediately surfaced a real unchecked call site in the
  reference assembly, where a resolved value went straight into
  `timedelta(days=...)`.

### Added
- **`resolve(db, spec, *, tenant_id=..., scope=...) -> T`** — the read a
  product should write. The spec is the key, so the declared type travels with
  it and every call site is checked.

### Why this had to land before any product cuts over
Fixing it afterwards would have meant migrating call sites twice — roughly 109
in `dotmac_sub` and ~331 in `dotmac_erp`.

## 0.1.0a21 — 2026-08-08

ADR-0009: a secret is held, never dereferenced. No migration.

### Added
- **`dotmac_kernel.secret_sources`** — a place to PUT secret material a product
  resolved from somewhere the kernel knows nothing about. `SecretSource` is a
  one-method protocol; `install_secret_source` loads it once at startup and
  `get_secret`/`require_secret` are dict lookups afterwards. Same semantics as
  `KeyProvider`: explicit `refresh_secrets()` for rotation, a failed refresh
  keeps the working set, a failing source raises rather than starting degraded,
  and names are logged but never values.

  The module performs no I/O and imports nothing that could — enforced, since
  the module that holds secrets must not also be able to fetch them.

### Decided (ADR-0009)
- **Nothing on the settings resolution path reaches a network**, for a value or
  a key. A value that cannot be held is not a setting. A row whose value merely
  looks like a store reference (`bao://...`) resolves to that string; the kernel
  does not recognise the scheme, does not fetch it, and does not fail.

  The rejected alternative — resolution *timing* as a kernel contract, with
  product-declared secret classes — would have baked one organisation's policy
  vocabulary into the kernel (the mistake ADR-0008 exists to prevent) and made
  an operational property negotiable per product. It also means a compliance
  ruling about where secrets may live is no longer a kernel input: it becomes a
  per-secret product question, answerable either way with no kernel change.

### Enforcement
- `tests/unit/test_secret_sources_no_network.py` — resolving a real encrypted secret,
  and a bulk read, with `socket.socket`/`socket.create_connection` patched to
  raise. Includes a sensitivity proof that the patch fires.
- `tests/architecture/test_secrets_are_held.py` — no module on the resolution
  path imports anything that could open a socket, with a sensitivity proof that
  the detector catches a planted import.

## 0.1.0a20 — 2026-08-08

A seam for supplying settings encryption keys from a secret store, and a fix
for key material appearing in reprs. No migration.

### Added
- **`KeyProvider`** — a structural protocol (one method, `load_keys`) for
  deployments whose encryption keys live in a secret store rather than the
  environment. `install_key_provider(provider)` loads it ONCE and holds the
  result; `refresh_keys()` re-reads it; `clear_key_provider()` falls back to
  the environment.

  Reading KEYS from a store is safe where reading VALUES from one is not:
  settings resolution is a per-request read path, so putting a store on it
  turns that store's outage into a total outage — but a key fetched at startup
  is already in the process, and the same outage an hour later is invisible.
  Rotation is therefore explicit rather than a TTL, and a provider that fails
  raises at install rather than letting a process start with no keys and
  silently degrade every secret to its spec default. There is no
  degraded-start option, deliberately.

  The kernel ships no provider and no secret-store client; the implementation
  and its dependency stay in the product.

### Fixed
- **Key material no longer appears in `EncryptionKey` / `Keyring` reprs.** The
  default dataclass repr printed `material=<the key>`, and a repr is reached
  from places nobody audits — an exception traceback, a debug log, a failed
  assertion. Key ids and statuses are still shown, so a keyring stays
  debuggable. A `KeyProvider` failure likewise reports only the exception TYPE,
  because a store client's error can quote the payload it choked on.

### Unchanged
- With no provider installed, keys come from the environment exactly as before,
  re-read on each use so a rotated variable still takes effect.

## 0.1.0a19 — 2026-08-08

Settings change actor, write-time spec enforcement, and environment variables as
a bootstrap rather than a resolution-time fallback. Migration `0017`.

### Changed — BREAKING (behaviour)
- **`SettingSpec.env_var` no longer participates in resolution.** It is read
  once at startup by the new `seed_settings_from_env`, which creates the
  platform row when none exists and never overwrites one that does. Nothing
  consults the environment at read time, and `SettingSource` no longer has an
  `"env"` member.

  A live env fallback makes the resolved value depend on which process asked,
  leaves it with no history and no owner, and makes a database restore fail to
  reproduce it. `create_app` calls the seed in its lifespan just before
  `validate_required_settings`, so a required setting configured by environment
  still counts as configured — but a deployment that relied on an environment
  variable silently overriding a *missing* row now gets a real, visible,
  editable row instead.
- **A write to a spec'd key is validated against its spec** and rejected with
  `BadRequestError` if the spec would reject it. A value that only the old,
  unvalidated write path could store now fails at the write. Values are also
  canonicalised on the way in (a form's `"30"` stores as `30`).
- **`register_specs` raises on a duplicate key** (`DuplicateSettingSpecError`)
  when two modules declare the same `(domain, key)` with different definitions,
  and on a spec whose own `default` its own constraints reject
  (`InvalidSpecDefaultError`). Both previously registered silently.

### Added
- **`SettingChangeContext`** — a frozen actor record (`actor_party_id`,
  `actor_kind`, `reason`) accepted by the write functions and stored on the
  history row. Migration `0017` adds the three columns. A history row that
  records what changed but not who changed it cannot answer the question it
  exists to answer, and requiring a join to audit to name the actor costs an
  adopting product a capability it already has.
- **`seed_settings_from_env(db)`** — the bootstrap described above. Idempotent
  and one-way; an empty variable is treated as unset.
- **`clear_by_key`** — removes a row so resolution falls through to the next
  scope. `upsert_by_key(None)` stored a null; it did not un-set.

### Changed
- `resolve_many` consults the read cache, so a screen resolving many keys no
  longer issues one query per key.

## 0.1.0a18 — 2026-08-08

Per-scope requirements, per-tenant encryption keys, and history retention. No
migration.

### Changed — BREAKING (API)
- **`SettingSpec.required` becomes `required_at`**, naming the SCOPE KIND at
  which a setting must be configured. A bool could only ever express the
  deployment case, so "every tenant must set a billing contact" had no way to be
  stated. `required_at="platform"` is the old behaviour.
- **`Keyring.active` is a method taking an optional tenant**, not a property.

### Added
- **`missing_required_settings(db, scope=...)`** — what is unconfigured AT ONE
  SCOPE. Startup still checks only the deployment's own prerequisites: a tenant
  that does not exist yet cannot be missing anything, and enumerating every
  tenant at boot would make startup cost grow with the customer count. Callers
  ask for a scope when it matters — provisioning a tenant, opening a site.
- **Per-tenant encryption keys (BYOK)** — a keyring entry may name a
  `tenant_id`. That tenant's writes use its own key; everything else uses the
  deployment key, so the common case is unchanged. Possible without a format
  change because `enc:<key_id>:<token>` already names the key that wrote a
  value — the same property that made rotation possible. At most one active key
  PER OWNER. `reencrypt_secrets` rewrites each row onto ITS owner's key.
  Decryption refuses a ciphertext naming another tenant's key: RLS should make
  that unreachable, which is why it is worth asserting.
- **`prune_setting_history`** — `DomainSettingHistory` had no retention and grew
  for the life of the deployment. Append-only is about who may rewrite history,
  not about keeping it forever. A function a caller schedules, not something the
  write path does: pruning inside a write would make an ordinary change
  occasionally do unbounded work.

## 0.1.0a17 — 2026-08-08

Bulk settings reads, and a setting change that announces itself. No migration.

### Added
- **`resolve_many`** — resolves many keys of one domain at one scope in ONE
  QUERY PER LEVEL of the chain, rather than up to one per key per level. A
  settings screen goes from ~40 queries to 2. `keys=None` means the whole
  domain, which is what such a screen actually wants. Precedence, coercion and
  the degrade-to-default rule are shared with the single-key path (`_finish`)
  deliberately: two implementations would drift, and a page reading in bulk
  would quietly disagree with the same settings read one at a time.
- **`settings.changed` outbox events** — a setting change was invisible to
  anything holding derived state, and the kernel already had an outbox it was
  not using. Tenant-scoped writes use `enqueue_event`, platform writes
  `enqueue_platform_event`. **The value is never in the payload**: a subscriber
  resolves it, so there is one reader of the value and no secret travels through
  a delivery pipeline with its own retention. A failed enqueue is logged and
  swallowed — a notification that cannot be sent must not roll back the change
  it describes. OFF unless `SETTINGS_CHANGE_EVENTS` is set, because an event
  with no relay running is a row that accumulates forever.

## 0.1.0a16 — 2026-08-08

Settings hierarchies gain arbitrary depth, and `tenant_id` stops carrying two
meanings. Migration `0016`. **No RLS policy is touched.**

### Changed — BREAKING (database, API)
- **`tenant_id` now carries isolation and only isolation.** It used to mean both
  "which tenant owns this row" (what RLS keys on) and "how specific this value
  is" (what resolution walks), which capped the hierarchy at platform-or-tenant
  because there was nowhere to put a third level.
- **`scope_kind` (NOT NULL) and `scope_id` carry precedence**, always within the
  tenant above. `NULL` never means "some level": meaning-by-absence is the
  convention that let `dotmac_erp` hold duplicate global settings.
- **The two partial unique indexes become ONE** over `COALESCE`d columns.
  Postgres treats every NULL as distinct inside a unique index, so a nullable
  column in one admits duplicates; coalescing removes the NULL and closes the
  bug class.
- `SettingSource` widens from a closed `Literal` to `str` — it now reports the
  scope kind that won. The kernel's own two still render as `"tenant"` and
  `"platform"`, so nothing visible changes today.
- Cache, resolver and writer signatures accept `scope=`; `tenant_id=` remains
  the shorthand for the common case. Passing both raises.

### Added
- **`dotmac_kernel.setting_scopes`** — `SettingScope` (which refuses to
  construct a non-platform scope without a tenant, so isolation stays a stored
  fact), `ScopeKindSpec`/`ScopeKindRegistry` (the seventh declaration registry,
  ranked), and `resolution_chain`. A product declares `site` and `user` with
  ranks and the resolver walks user → site → tenant → platform → env → default
  with no edit to the resolver.

## 0.1.0a15 — 2026-08-08

Setting value types become open and registered, and each type owns its own
encoding. Migration `0015`.

### Changed — BREAKING (database)
- **`SettingValueType` is an open registered string, not a four-member enum**;
  `ck_domain_settings_value_type` is dropped. The same closed-list defect `0014`
  removed from `domain`, one column across.
- **The value-alignment CHECK no longer names types.** It permitted `value_json`
  only when `value_type = 'json'`, so a new JSON-stored type could not be
  written at all. It now states the invariant that actually holds: exactly one
  value column is populated.
- **`value_json` stores SQL NULL, not the JSON text `null`.** SQLAlchemy's JSON
  type serialises Python `None` as JSON null unless `none_as_null=True`, so "no
  JSON value" was indistinguishable from "a JSON null value" and every
  `value_json IS NULL` predicate silently never matched. Migration `0015`
  backfills rows already written that way.

### Added
- **`dotmac_kernel.setting_value_types`** — `ValueTypeSpec` owns BOTH directions
  of a type's encoding (`from_storage`/`to_storage`) as a matched pair, replacing
  three separate if-ladders in the resolver that each knew part of what a type
  meant. Adding a type is one declaration; a single round-trip test covers every
  type at once. The sixth declaration registry (ADR-0008), declared on manifests
  as `setting_value_types`.
- **`money` as a first-class value type**, stored as
  `{"amount": "<decimal string>", "currency": "<ISO-4217>"}` over
  `dotmac_kernel.money`. The amount is a STRING because JSON numbers are IEEE
  doubles in most parsers, and exactness is the point; a bare number is rejected
  because it cannot name its currency. This is ADR-0003's exact-Money rule
  finally expressible as a setting.
- Read stays tolerant and write strict: `from_storage` returns `None` for
  anything unreadable (the resolver degrades to the spec default), while
  `to_storage` raises so a caller can still be told it is wrong.

## 0.1.0a14 — 2026-08-08

Settings subsystem re-based on the products' proven implementation: open setting
domains, richer specs, at-rest encryption with a rotatable keyring, change
history, and a scope-safe read cache. Migration `0014`.

### Changed — BREAKING (database)
- **`SettingDomain` is an open registered string, not a five-member enum**, and
  `domain_settings.domain` is a plain `String(120)` — migration `0014` drops the
  `ck_domain_settings_domain` CHECK. A kernel that enumerates its consumers'
  setting domains needs a migration every time a product invents one: this repo
  declares five, `dotmac_erp` runs twenty-one. Kernel-owned domains stay bound
  as class attributes (`SettingDomain.branding`), so existing call sites are
  unchanged; a product constructs its own (`SettingDomain("payroll")`).
  Downgrade is lossy — rows outside the original five cannot satisfy a restored
  constraint.

### Added
- **`dotmac_kernel.settings_cache`** — a read cache for resolved settings whose
  keys carry their scope by construction (`dotmac_kernel.cache.cache_key`, whose
  `scope` is keyword-only with no default). Invalidation happens at the write,
  not on a TTL: a tenant write drops that tenant's entry, a platform write drops
  EVERY scope's entry for that setting, because a tenant without a row of its
  own inherits the platform value. Secrets are never cached — encrypting at rest
  and then putting the plaintext in a shared store gives most of that back.
  **OFF unless a store is installed**, and `create_app` installs none: a delete
  only reaches the process that performs it, so a per-process cache under
  multiple workers would make a setting change appear not to take effect on some
  requests. A single-process deployment installs `MemoryCache()`; a multi-worker
  one installs a shared store.
- **`DomainSettingHistory`** (migration `0014`) — one row per value transition,
  answering "what was this before" which `AuditEvent` cannot: the audit trail
  records that a change happened, not what the value was. The two are split
  deliberately — this table does NOT record the actor, because
  `write_audit_event` is the one writer of who-did-what and duplicating it here
  would create a second authority that drifts. **A secret's value is never
  recorded**: `value_before`/`value_after` stay NULL and `secret_changed` marks
  the transition, so rotating a compromised credential does not leave it
  readable in the table that explains the rotation. Append-only, enforced twice
  (no UPDATE/DELETE policy and no UPDATE/DELETE grant); tenancy and the RLS
  split mirror `domain_settings`, with the isolation canary the
  nullable-tenant exception requires.
- **`dotmac_kernel.settings_crypto`** — at-rest Fernet encryption of any setting
  whose spec sets `is_secret`. `is_secret` previously only masked the value in
  the admin API, which protects the screen and nothing else: a dump, a replica
  or a backup still carried the plaintext. Applied at the three call sites in
  `settings_resolver` (one reader, two writers). **Fail closed on write, tolerant
  on read** — writing a secret with no usable key raises
  `SettingsEncryptionError` rather than storing plaintext, while reads pass
  legacy plaintext through and degrade an undecryptable value to the spec
  default. Key from `SETTINGS_ENCRYPTION_KEY` or a file named by
  `SETTINGS_ENCRYPTION_KEY_FILE`, or a rotatable keyring in
  `SETTINGS_ENCRYPTION_KEYS`; the kernel never fetches a secret over the
  network, because settings resolution is a per-request read path, and every
  secret manager can render to an env var or a file. The stored form is
  `enc:<key_id>:<token>` — **the key id is in the ciphertext because a Fernet
  token does not carry one**, and without it rotation would silently substitute
  spec defaults for credentials the new key cannot read. Keyring statuses match
  `licensing`'s (`active` encrypts and decrypts, exactly one; `retired`
  decrypts only; `revoked` decrypts nothing), and `reencrypt_secrets` is the
  idempotent, resumable second half of a rotation. `enc:` prefix
  and scheme match `dotmac_erp`'s. Needs the new `settings-crypto` extra —
  `cryptography` stays optional and is imported lazily, as `licensing` does.
- **`SettingSpec.env_var`, `.required`, `.description`**, each with a real
  consumer. `env_var` is read in the ONE resolver, BELOW both rows and ABOVE the
  spec default: an env var is deployment-scoped so it must not beat a stored
  row, but it is a real operator decision so it must beat a shipped default —
  new `SettingSource` value `"env"`. `required` is checked at startup by
  `validate_required_settings`, which `create_app` runs after seeds, fatal in
  production and a warning elsewhere. `description` renders on the settings list
  and editor.
- **`dotmac_kernel.setting_domains.SettingDomainRegistry`** — the fifth manifest
  declaration registry, alongside permissions, capabilities, audit actions and
  feature flags. A module declares `setting_domains` on its manifest;
  `create_app` installs the registry from the INSTALLED module set; the settings
  write path rejects an undeclared domain (`UndeclaredSettingDomainError`), and
  the settings admin API 404s an unknown domain in a URL. Not-installed raises
  `SettingDomainsNotInstalledError`, distinct from installed-and-empty.
- `setting_domains` on `FeatureManifest` and `ModuleManifest`, carried through by
  `ModuleManifest.from_feature`.
- **ADR-0008** makes the registry shape the standard: a kernel-level vocabulary
  whose members belong to modules is declared on manifests and validated by a
  registry — never a kernel enum, a fixed list, or a CHECK constraint.

## 0.1.0a13 — 2026-08-07

Seventeenth alpha. **Module control-plane directive step 6: the platform
administration surface** — the operable half of steps 4 and 5. No migration.

### Added
- **`/platform/*` HTML surface** (`dotmac_kernel.platform_web`): module
  inventory, deployment-scope feature-flag overrides, and per-tenant
  entitlements. It lives in the kernel because everything it administers is
  kernel-owned — the module registry, the flag catalogue and its overrides, the
  capability catalogue and the grant store. The tenant portal is the opposite
  case (its screens are the assembly's features), which is why that one composes
  from feature `web_routers` and this one does not.
- **`require_platform_web_auth`** — the platform plane's cookie guard, reading
  its own cookie and handing the token to `authenticate_platform_request`, the
  SAME seam the bearer guard uses. Any tightening of platform token validation
  lands once and both surfaces get it.
- `WebAuthRedirect` gained `login_path`, so one redirect concept serves two
  front doors rather than a second exception and handler drifting apart.

### Notes
- The two planes never share a guard, a cookie, or a layout, and the surface
  404s off the platform host — it does not appear to exist on a tenant's domain.
- The entitlement screens are PER-TENANT rather than one fleet-wide matrix, and
  that is forced by the data model rather than chosen for looks:
  `tenant_entitlement_grants` carries only a `tenant_id = app_current_tenant_id()`
  policy, and `platform_api` never sets a tenant context — so it reads nothing
  without one. The screens use the `provision_tenant` idiom (set the context for
  the transaction), which makes per-tenant the only coherent shape.
- Module enable/disable is deliberately absent. A module's tables and migrations
  are part of the image; ADR-0003 restricts the admin UI to enabling
  already-installed, migrated, dependency-complete code, and a toggle here would
  imply data can be switched off.
- Routes read `await request.form()` rather than declaring `Form(...)` params:
  FastAPI's `Form()` requires `python-multipart` at route-definition time, and
  the kernel deliberately does not depend on it. Declaring one would break
  `import dotmac_kernel` for every clean consumer.

Sixteenth alpha. **Module control-plane directive step 5: typed feature flags**,
plus the cache-key convention they are the first consumer of. Migration `0013`
(kernel head advances from `0012`).

### Added
- **`dotmac_kernel.cache`** — the ONE place a cache key is built. Scope is a
  TYPE (`TenantScope` / `PlatformScope`), not a `tenant_id: UUID | None`
  parameter: with a nullable parameter, "I forgot the tenant" and "this is
  deliberately deployment-wide" produce the SAME key, and the platform entry
  silently becomes the bucket every unscoped read lands in. Omitting `scope=` is
  a `TypeError`; `t=<uuid>` and the literal `platform` are structurally
  different, so no tenant identifier can occupy the platform entry. `version=`
  retires a whole generation of entries without a delete sweep.

  Landed before the first tenant-keyed cache deliberately — the entitlement
  guard added in `0.1.0a13` was the first request-time consumer of tenant-scoped
  state, which closed the window in which this could be added for free.
- **`dotmac_kernel.flags`** — `FeatureFlagSpec` (code, value_type, default,
  owner, description, allowed_scopes, expires_on, operational) and `evaluate`,
  which returns a `FlagEvaluation`, never a bare bool: "it was on" is useless in
  an incident, "it was on because tenant override <rule> set it against a
  default of off" is not.

  Precedence, highest first: **kill switch** (outranks everything, including a
  rollout — the person turning a feature off at 3am must not have to unwind
  every override first, and it forces OFF rather than back-to-default, or a
  default of True would make it a no-op), tenant override, tenant rollout,
  platform override, platform rollout, declared default.

  Rollouts hash `(flag code, subject)`: deterministic, so a tenant does not flip
  between requests, and salted by code so two flags at 50% do not select the
  same half of the fleet.
- **`feature_flag_overrides`** (migration `0013`) — deployment- and tenant-scope
  overrides. Nullable `tenant_id` following `domain_settings`, the documented
  exception to hard rule 11, with the same asymmetric RLS: read own-or-platform,
  write own-only, plus a `platform_api`-only policy for the NULL-tenant rows.
  Two PARTIAL unique indexes, because Postgres treats NULL as distinct from
  every other NULL.
- **`resolve_flag(db, code, tenant_id=...)`** — the one entry point a service
  calls. It loads the overrides in scope, derives the invalidation version from
  them, and evaluates through the scoped cache, so a caller cannot evaluate
  against another tenant's overrides or skip the version.
- **`ModuleManifest.feature_flags` / `FeatureManifest.feature_flags`** — flags
  are declared by their owning module, like permissions and capabilities.

### Governance
Flag codes and permission/capability codes are DISJOINT namespaces — the
executable form of "flags cannot grant permissions". Every declared flag has a
real consumer, every flag has an owner, and an expired flag fails the BUILD
rather than production: an expiry must never take a feature down for users, it
must force a decision in CI.

Fifteenth alpha. Closes **module control-plane directive step 4**: tenant
entitlements become an ENFORCED request-time decision instead of a store with no
consumer. No migration in the kernel; the reference assembly ships `a004` to
backfill grants for the capabilities it begins gating.

### Added
- **`dotmac_kernel.deps.require_capability(code)`** — the tenant-entitlement
  guard, and the counterpart to `require_permission`. A permission asks "may
  this ACTOR do it?"; a capability asks "does this TENANT have the feature at
  all?". Both compose on a route and neither substitutes for the other.

  The decision is local and explainable — a pure read of the grant store. A
  request-time check never calls a payment provider and never validates a
  licence over the network (ADR-0003), which is why the signed-licence receiver
  PROJECTS into grants rather than being consulted per request. Denials carry
  the stable reason code (`not_granted` / `revoked`) so an operator can tell
  "never had it" from "had it and lost it" without reading the database. The
  admitting decision is RETURNED, so a route needing the grant's `limits` reads
  them from the same decision that let it in.
- **`install_capabilities` / `active_capabilities`** — the process-active
  capability catalogue, the same shape as the permission and audit-action
  seams, installed by `create_app` from the INSTALLED module set. Empty means
  deny: an uninstalled catalogue must not silently entitle every tenant.
- **Boot-time validation of referenced capability codes.** A mounted route
  referencing an undeclared code fails the BOOT. Left to request time it would
  deny every tenant forever on a route that looks correctly wired — which reads
  as an operations problem in the grant table rather than a typo in a
  declaration.
- **`CapabilitySpec`** — a capability is now a typed declaration
  (`code`, `description`, `default_granted`) rather than a bare string.
  `default_granted` answers the question enforcement forces: what does a newly
  provisioned tenant get? It is per-capability and per-product — a self-hosted
  deployment bundles a feature and expects it to work on day one, a SaaS
  deployment sells the same one default-off — and it is a DECLARATION the
  provisioning service applies, never a plan-name or payment branch in a route.

### Changed
- **`ModuleManifest.capabilities` / `FeatureManifest.capabilities` accept
  `str | CapabilitySpec`.** A bare string still works and means
  `default_granted=True` — exactly what those declarations meant before
  enforcement existed — so no existing manifest changes behaviour. Consumers
  that iterate the field now receive whatever was declared; use
  `CapabilitySpec.coerce` (or the catalogue) to normalise.
- `create_app`'s route walker is one function over both declaration kinds
  rather than a permission-specific copy.

Fourteenth alpha. Opens the two seams the FIRST STATEFUL MODULE needs, and makes
its namespace allocation (ADR-0006 D1 / M1). Additive only; no migration, kernel
head stays `0012`.

### Added
- **`ProductAssemblySpec.packaged_template_dirs`** + **`dotmac_kernel.templating
  .compose_templates`** — template directories belonging to installed packages
  (an installable module's admin screens, a packaged theme), layered UNDER the
  assembly's own directory and OVER the kernel's, in declaration order. This is
  what lets a stateful module ship a `/admin/...` surface at all: a module is a
  pip-installed package, so its Jinja files are package data outside any
  assembly's template root, and the single ChoiceLoader could previously hold
  exactly one assembly directory.

  `compose_templates` is now the ONE loader authority and `create_app` calls it
  unconditionally; `use_assembly_templates` is retained as the published
  single-layer spelling and delegates to it. Two independent setters would each
  have had to guess what the other installed, and the last caller would silently
  drop the other's layer. A consequence worth knowing: an empty composition
  RESETS to kernel-only, so a second `create_app` in one process no longer
  inherits a previous spec's override.
- **`mod_tstudio` ledger allocation** — `TEMPLATE_STUDIO_MIGRATION_OWNER` in
  `dotmac_kernel.namespaces`, the first installable module in
  `MIGRATION_OWNER_LEDGER` (owner `template_studio`, prefix `ts`, schema
  `mod_tstudio`). Per D1's own rule, the row lands in the same change as the
  module's manifest.

### Changed
- **`dotmac_kernel.testing.create_test_engine` attaches module schemas.** A
  stateful module's models are bound to `mod_<short_code>`, so the ORM emits
  fully qualified `mod_x.thing` — which plain SQLite rejects. Each distinct
  schema in `Base.metadata` is now ATTACHed as its own in-memory database before
  `create_all`. Deliberately ATTACH and not a `schema_translate_map`: translating
  the schema away would make the unit lane exercise unqualified SQL no deployment
  runs, hiding precisely the qualification defects D1's gate exists to catch.

Thirteenth alpha. Adds the **presentation-package composition slots** an assembly
needs to adopt a shared design system (ADR-0006 U1). Additive only; no migration,
kernel head stays `0012`.

### Added
- **`ProductAssemblySpec.packaged_static_dirs`** — static directories belonging
  to installed presentation packages (a `dotmac-ui` release, a `dotmac-theme-*`),
  layered UNDER the assembly's own `assembly_static_dir` and OVER the kernel's,
  in declaration order. Kept separate from `assembly_static_dir` because they are
  different authorities: that one is the product's own source, these are
  versioned package data the product composes and must not edit. First match
  still wins, so a product can shadow one file from a shipped design system
  without vendoring the rest of it.
- **`ProductAssemblySpec.stylesheets`** + **`dotmac_kernel.templating
  .install_stylesheets`** — extra stylesheet URLs rendered into every page's
  `<head>` after the kernel's own, exposed to templates as the process-static
  `extra_stylesheets` Jinja global (default `()`, so a render that never called
  the installer degrades rather than raising). `create_app` installs them, and
  installs `()` when `web_enabled` is False: an API-only deployment has no
  `<head>` to advertise a stylesheet for.

**The kernel deliberately does not know what those URLs and directories are
for.** ADR-0006 § 2 fixes the dependency direction as `assembly → module →
dotmac-ui → dotmac-kernel`; a kernel that reached forward into the presentation
system would make the UI package un-releasable independently. So these are
anonymous slots an assembly fills — the kernel never imports, names, or resolves
a presentation package, and a new import-linter contract ("Kernel must not import
the UI package") holds that. URLs rather than paths for `stylesheets` because the
assembly, not the kernel, owns the mapping from a package's static directory to a
URL.

## 0.1.0a12 — 2026-08-06

Twelfth alpha. Adds **per-module Postgres schema namespaces and registered
Alembic migration prefixes** — D1 of the white-label foundation programme
(ADR-0006 § "Decision amendment — 2026-08-02"), the last blocker for stateful
module composition. No migration; the kernel head stays `0012` and every
existing revision id is unchanged.

### Added
- **`dotmac_kernel.namespaces`** — the D1 authority. One immutable
  `mod_<short_code>` Postgres schema per STATEFUL module, plus an immutable,
  globally unique short migration prefix and branch label per migration owner.
  `NamespaceRegistry` is construction-is-validation, like `PermissionCatalogue`
  before it: it refuses a composition with a duplicate schema claim
  (`DuplicateSchemaError`), duplicate migration prefix
  (`DuplicateMigrationPrefixError`), duplicate branch label
  (`DuplicateBranchLabelError`) or contested table (`DuplicateTableOwnerError`).

  This answers verified evidence, not a hypothetical:
  `docs/inventories/migration-collisions.md` found `starter ∩ ERP` colliding on
  `audit_events`, `domain_settings`, `people`, `person_roles`, `roles`,
  `user_credentials` and `starter ∩ Sub` on `parties`, `party_roles` — sixteen
  of seventeen duplicate names same-name/**different-shape**, the failure mode
  that corrupts quietly rather than erroring loudly.

- **`MIGRATION_OWNER_LEDGER`** — the checked-in, kernel-shipped allocation
  record, and the reason "globally unique" can be true across Dotmac repos: the
  kernel is the shared dependency, so allocations are registered once. A
  stateful module absent from it (`UnallocatedNamespaceError`) or contradicting
  it (`NamespaceAllocationError`) cannot be registered. Ships with the two host
  owners only — `kernel` and `assembly`, both writing to `public`.

- **`ModuleManifest` D1 declaration fields** — `short_code`,
  `migration_prefix`, `migration_branch`, `tables`. `db_schema` is a *derived,
  read-only* property built only through `module_schema()`, so a namespace can
  never be inferred from a display name and there is no settable attribute to
  re-point at runtime. A manifest is either fully stateful or fully stateless;
  a half-declaration (tables with no schema) is rejected, because its tables
  would land in `public`.

- **`ModuleRegistry` now assigns namespaces.** It builds the `NamespaceRegistry`
  during construction and exposes it via `namespaces()`; `inventory_payload()`
  gained a `migration_owners` block and each inventory row a `db_schema` /
  `migration_branch`, so any `alembic_version` row is explainable from the
  inventory alone.

- **`dotmac_kernel.migrations.gate`** — the composed CI gate. Statically (AST,
  no imports, no database) loads every selected version location and rejects
  duplicate revisions, unregistered/duplicate prefixes, duplicate branch
  labels, duplicate schema claims and duplicate table ownership; it also
  enforces one lineage root per owner, `down_revision` never crossing owners
  (cross-lineage ordering is `depends_on`), revision ids inside
  `alembic_version.version_num`'s **VARCHAR(32)**, and module DDL that names
  its schema instead of relying on `search_path`. Locations are attributed to
  owners through their lineage root's branch label, so there is no second
  location→owner map to drift from `alembic.ini`.

- **`dotmac_kernel.migrations.catalog`** — the post-migration live-catalog
  contract, applying the kernel RLS/grant rules across every registered module
  schema: RLS ENABLEd + FORCEd, a policy present, `tenant_id NOT NULL` (or the
  EXISTS-join subtype pattern), unique constraints that include `tenant_id`,
  composite tenant FKs, manifest-vs-live table ownership, and no module table
  squatting in `public`. Split into parameterised SQL builders plus a pure
  `audit_snapshot` decision function, so the contract is fully unit-testable
  without Postgres.

- **`revision_id(prefix, sequence, slug)`**, `qualified()`,
  `schema_table_args()` — the helpers that make the `<prefix>_<sequence>_<slug>`
  format and full schema qualification the path of least resistance.
  `revision_id` raises rather than truncating past 32 characters, a limit that
  otherwise surfaces only mid-deploy against a real database.

### Enforcement hardening
- The allocation ledger is validated as a whole even when an allocated module
  is not installed, so fleet-wide schema/prefix/branch uniqueness cannot hide
  a collision in two dormant rows.
- The static migration scanner follows local `upgrade()` helpers, understands
  typed Alembic metadata and `module_schema()` constants, checks imperative and
  inline foreign keys, treats an empty `tables` declaration as owning nothing,
  and rejects a qualified DDL write aimed at another module's schema.
- The host `public`-schema audit now consumes the kernel catalog's canonical
  UNIQUE-constraint query and enforces the composite-unique rule it already
  claimed under hard rule 11; its sensitivity canary covers the failure path.

### Compatibility
- **`public` is a compatibility namespace, not a shared one.** It remains the
  kernel's and the one host assembly's, and is explicitly unavailable to
  installable modules (`HostSchemaClaimError`).
- **The `kernel` and `assembly` lineages are grandfathered.** Their revision
  ids (`0001_initial_tenant_schema`, `a001_adopt_cfd`, …) are already recorded
  in live `alembic_version` rows, so they keep their original format via
  `MigrationOwner.legacy_revision_pattern` and are exempt from the strict
  `<prefix>_<sequence>_<slug>` and `schema=` rules. Every installable module
  gets the strict rules.
- Purely additive: no existing public name changed, and every existing manifest
  (including a plain `FeatureManifest`) is stateless under D1 and validates
  unchanged.

## 0.1.0a11 — 2026-08-06

> **Amended 2026-08-03.** `active_audit_actions()` no longer defaults to an
> empty registry. NOT INSTALLED and INSTALLED-AND-EMPTY are now different
> states: the former raises `AuditActionsNotInstalledError` (a configuration
> error), the latter still rejects each write as undeclared. The original
> default told a process that builds no app — a worker, a Celery task, a CLI, a
> migration helper — that its perfectly well-declared action "is not declared by
> any installed module", pointing the reader at the manifests when the actual
> fault was that the vocabulary was never loaded. `dotmac_kernel.permissions`
> deliberately keeps its empty default: an uninstalled permission catalogue
> DENIES, which is the safe answer for an authorization check, whereas an
> uninstalled audit registry would reject every write inside the caller's
> transaction and turn a wiring mistake into a failed business operation.

Eleventh alpha. Adds the **manifest permission and audit-action declarations**
together with the catalogues that consume them — step 3 of the module
control-plane program
(`docs/superpowers/reviews/2026-07-18-module-control-plane-directive.md`; F2 of
the white-label foundation programme, ADR-0006). No migration; the kernel head
stays `0012`.

### Added
- **`dotmac_kernel.permissions`** — `PermissionSpec` (a permission a module
  declares it OWNS: `code`, `description`, and `default_roles`, the role slugs
  whose holders satisfy it) and `PermissionCatalogue`, the one authority on "is
  this permission real, and who may hold it?". Sibling of `CapabilityCatalogue`
  by design — same shape, same fail-closed posture, same invariant: a code has
  exactly one owning module (`DuplicatePermissionError`) and may never be
  invented at a reference site (`UndeclaredPermissionError`).

  The two catalogues gate different things and must not be conflated:
  capability answers "is this TENANT entitled?", permission answers "does this
  ACTOR hold it?". `default_roles` is the code-declared default binding — the
  same relationship `SettingSpec.default` has to a `domain_settings` row, not a
  second authority; tenant-configurable role→permission grants are a later step
  that layers over it.

- **`dotmac_kernel.deps.require_permission(code)`** — the guard that consumes the
  catalogue, and the reason the field is not inert. It resolves the declared spec
  at request time and requires the actor to hold one of its `default_roles` (403
  otherwise): a strict generalisation of `require_role`, which remains supported
  as the raw role check underneath. Both now share one `_holds_any_role` query,
  so a fix to the tenant scoping or the join lands once for both.

- **`create_app` fails the BOOT on an undeclared permission reference.** The
  dependency `require_permission` returns carries its code; after mounting,
  `create_app` walks every mounted route and raises `UndeclaredPermissionError`
  naming the route and the code. A typo therefore stops the boot instead of
  surfacing as a mystery 403 on the first request that reaches that route. Scoped
  to MOUNTED routes: importing a module's routers without mounting them cannot
  fail an assembly for a code it never exposes.

- **`dotmac_kernel.audit_actions`** — `AuditActionRegistry`, the same catalogue
  shape for the audit trail's vocabulary (`DuplicateAuditActionError`,
  `UndeclaredAuditActionError`). An action is a bare code, not a spec: unlike a
  permission it carries no binding, because the trail records and decides nothing.

- **`write_audit_event` validates its `action`** against the active registry
  BEFORE adding anything to the session, so a rejected write leaves no partial
  state. `audit_events.action` was free text, so any typo (`"role.grant"` vs
  `"role.granted"`) silently produced a second, near-identical action nobody would
  ever query for — and an audit trail missing events you believe you are reading
  is worse than one that is obviously empty. `write_platform_audit_event` is
  deliberately NOT validated the same way: platform actions are written by the
  kernel's own control plane, which has no module manifest to declare them on.

- **`install_permissions` / `install_audit_actions`** (+ `active_permissions` /
  `active_audit_actions`) — the process-active install, the same pattern
  `install_surface_globals` already uses, because a request-time guard and a
  service-time writer cannot be handed a catalogue as an argument without
  threading it through every call site. `create_app` installs both from the
  INSTALLED module set (not the enabled subset: disabling a module must not turn
  a real code into an undeclared one). Permissions default to an EMPTY catalogue
  so an uninstalled authorization catalogue denies safely. Audit actions require
  an explicit installation; a missing installer raises
  `AuditActionsNotInstalledError`, while an installed-empty registry rejects
  every action as undeclared.

### Changed
- **`FeatureManifest` and `ModuleManifest` gained `permissions` and
  `audit_actions`.** Both default to `()`, and `ModuleManifest.from_feature`
  carries them across unchanged — a feature manifest declares them exactly like a
  module manifest, so a package does not have to migrate in order to declare.

### Compatibility
- **No breaking change to a public signature.** Every existing name keeps
  working; `require_role` is untouched and remains supported.
- **One behavior change to be aware of when adopting:** `write_audit_event` now
  REJECTS an action no installed module declares. An assembly upgrading to this
  version must add each action it writes to the writing module's manifest
  (`audit_actions=(...)`), and a consumer that builds an app WITHOUT `create_app`
  must call `install_audit_actions` itself — a missing installer is a distinct
  configuration error and an explicitly empty registry rejects everything.
- The directive's remaining manifest fields (`settings`, `feature_flags`,
  `entity_types`, `health_checks`) are still deliberately NOT added. Same reason
  as in `0.1.0a10`: each lands with the registry code that derives behavior from
  it.

## 0.1.0a10 — 2026-08-06

Tenth alpha. Adds the **module manifest and registry** — step 2 of the module
control-plane program (`docs/superpowers/reviews/2026-07-18-module-control-plane-directive.md`,
authorized by ADR-0003 and constrained by ADR-0006). No migration; the kernel
head stays `0012`.

### Added
- **`dotmac_kernel.modules`** — `ModuleManifest`, the versioned expansion of
  `FeatureManifest` (`code`, `version`, `contract_version`, `dependencies` on
  top of the existing router/nav/capability/seed surface), and `ModuleRegistry`,
  the one authority on whether an installed module set is coherent.

  Construction IS validation, fail-closed on four independent checks, each with
  its own named error under a shared `ModuleRegistryError` base: a duplicate
  `code` (`DuplicateModuleError`), a `contract_version` outside
  `SUPPORTED_MODULE_CONTRACT_VERSIONS` (`ModuleContractVersionError`), a
  dependency on a code that is not installed (`MissingModuleDependencyError`),
  and a dependency cycle (`ModuleDependencyCycleError`, whose message names the
  actual path rather than merely asserting one exists).

  `startup_order()` is a pure function of (declaration order, dependency edges):
  dependencies first, **declaration order as the tiebreak**. Declaration order,
  not alphabetical, is load-bearing — an assembly's module list is a deliberate
  mount order and route matching is first-match-wins, so adopting the registry
  must not silently reorder an assembly whose modules declare no dependencies.
  For every `FeatureManifest` shipping today that means the order is provably
  identical to before.

  `enabled_codes`/`enabled_order` make "deployment-enabled" one definition
  instead of three, and `enabled_order` fails closed when an enabled module
  depends on one that is NOT enabled: installed is not sufficient, and disabling
  a module something else needs is a misconfiguration that belongs at startup,
  not in a mystery 500.

  `inventory()` / `inventory_payload()` expose the installed-module/version
  inventory (`ModuleInventoryEntry`: code, version, contract version,
  dependencies, core, enabled) for health and diagnostics — sorted by code so
  two deployments' inventories are diffable.

- **`create_app` validates modules before mounting anything.** `spec.modules` is
  built into a `ModuleRegistry` first, so an incoherent set stops the boot
  rather than producing a half-mounted app, and surface globals, mounting, and
  seeds all walk that single deterministic order. The validated registry and its
  inventory are published on `app.state.module_registry` /
  `app.state.module_inventory`.

  Public `/health` is deliberately unchanged: it stays DB-free liveness and
  discloses nothing about what is installed. The kernel ships the inventory
  CONTRACT; the authenticated platform diagnostics surface is the control
  plane's own program step and composes `inventory_payload()`.

### Changed
- **`ProductAssemblySpec.modules` accepts `ModuleManifest` and `FeatureManifest`,
  freely mixed** (`AnyManifest`), which is what makes migrating an assembly's
  feature packages incremental. Same widening for `mount_features`,
  `install_surface_globals`, and `CapabilityCatalogue.from_manifests`.

### Compatibility
- **No breaking change.** `FeatureManifest` and every existing consumer keep
  working untouched, two ways: the registry adapts a feature automatically
  (`ModuleManifest.from_feature`, which carries every field across and invents
  neither a version nor a dependency — an unversioned module records the
  `UNVERSIONED` sentinel `"0.0.0"`), and `ModuleManifest` exposes read-only
  `name`/`routers` aliases for `code`/`api_routers` so manifest-walking code
  needs no call-site change.
- The directive's `permissions`, `settings`, `feature_flags`, `audit_actions`,
  `entity_types`, and `health_checks` manifest fields are deliberately NOT added
  yet. They belong to later program steps, and the same directive requires CI to
  fail when "a declaration has no consumer" — each lands with the registry code
  that derives behavior from it.
- The `kernel-floors` job now constructs a module graph, asserts its order,
  serializes the inventory, and proves a missing dependency fails closed at the
  floor.

## 0.1.0a9 — 2026-08-03

Ninth alpha. Adds the **applied-state envelope** — the structure a deployment
signs to prove WHO is reporting what it has applied, unblocking the WS8
production-readiness gate (ADR-0007). No migration; the kernel head stays
`0012`.

### Added
- **Applied-state envelope** (`dotmac_kernel.licensing`, ADR-0007) — the
  structure a DEPLOYMENT signs to prove who is reporting, the mirror of the
  licence envelope the vendor signs to prove what was issued. Deliberately a
  separate structure: the two travel in opposite directions under different key
  custody, so one trust structure covering both would let either party's key
  speak for the other.

  Fully typed and immutable: `AppliedStateEnvelope` (with `to_wire`/`from_wire`
  for transport), `DeploymentVerificationKey` (carrying the `deployment_ref` a
  `key_id` resolves to), `VerifiedAppliedState` (exposing the PROVEN
  `deployment_ref` plus `claim_matches_proof`), the `DeploymentSigner`
  protocol, `seal_applied_state` / `verify_applied_state`, and
  `APPLIED_STATE_ENVELOPE_SCHEMA` (`dotmac-applied-state-envelope/1`).

  The signature covers the EXACT payload bytes, carried as bytes on the
  envelope, so nothing re-serialises a payload to verify it.

  **`key_id` is signed, not merely carried.** Because `key_id` resolves to a
  deployment identity, leaving it unsigned made that identity forgeable:
  registering the SAME public key under a second `key_id` mapping to another
  deployment, then replaying a captured report with `key_id` swapped, verified
  successfully and attributed the report to the attacker's deployment. Found by
  review against the first implementation and now pinned by a canary. Note the
  weaker check that misses it — substituting a *different* key fails trivially,
  because its signature does not verify; only identical material under two ids
  exposes the hole. `applied_state_signing_input(key_id, payload)` is therefore
  canonical and length-delimited, since plain concatenation would let `("a",
  "bc")` and `("ab", "c")` share signing bytes.

  Two domains, not one: the possession challenge is signed by the same key over
  a vendor-chosen nonce, which would otherwise be a forgery oracle for reports.
- **`DeploymentPossessionChallenge`** — the typed, versioned
  (`dotmac-deployment-challenge/1`) proof-of-possession that moves a registered
  key from `pending` to `active`. Binds `challenge_id`, `key_id`,
  `deployment_ref`, a nonce with a minimum length, and a timezone-aware
  `expires_at` into its signing input, so a response is evidence for exactly one
  registration and cannot be carried to another or silently extended.
  `verify_possession` checks expiry BEFORE the signature — "expired" and "bad
  signature" send an operator to different places.
- **`DeploymentPossessionResponse` + `VerifiedDeploymentPossession`** — the
  answer is typed and versioned too (`dotmac-deployment-possession-response/1`),
  and `verify_possession` returns a value instead of `None`. A bare signature
  was cryptographically sufficient — every binding is in the challenge — but it
  carried no schema, so it could not be versioned, told apart from any other
  signature, or read by a consumer holding only the wire form; a naked
  signature between two planes is the one place Dotmac's typed-contract
  standard would have been broken.

  The response carries ONLY `challenge_id`, `key_id` and the signature, and
  `from_wire` REJECTS one that echoes the nonce, deployment or expiry — the
  issuer's stored challenge is authoritative for those, and a field accepted
  and ignored today is a field something reads tomorrow. The two identifiers
  are routing, not authority: verification requires them to match the stored
  record, and a response naming another challenge or key is a MISMATCH rather
  than a signature failure. `answer_possession_challenge` builds one on the
  receiver side (refusing to sign for a key the signer does not hold).
  `VerifiedDeploymentPossession` returns the proven `deployment_ref`, the
  `key_id` to activate and the `challenge_id` to consume — the vendor does both
  atomically; the kernel retires nothing.
- **`DeploymentSigner` owns BOTH halves of a deployment's identity** (renamed
  from `AppliedStateSigner`, which no longer described it). It carries
  `deployment_ref` alongside `key_id`, and both `seal_applied_state` and
  `answer_possession_challenge` verify both BEFORE calling `sign`.

  Checking `key_id` alone was a demonstrated defect: a challenge naming the
  signer's own key but a foreign `deployment_ref` was signed happily, minting
  a portable signed statement that this key proved possession for another
  deployment. The verifier refuses to activate on it, but ADR-0007 §1 sells
  these signatures as evidence any third party can check, so the artifact must
  never be produced. The rule the protocol now makes expressible: never sign a
  statement you cannot attest to. Refusal happens before `sign` — a signature
  discarded afterwards has still been computed — and a canary drives both
  paths with a signer that raises if invoked at all.

  The kernel owns the contract, the serialization and the conformance vectors.
  It owns NO production key custody and ships no production signer, exactly as
  it ships none for licences.
- **`FakeDeploymentSigner`** (`dotmac_kernel.testing`) — the deployment-side
  counterpart to `FakeLicenceSigner`, ephemeral in-memory Ed25519. Includes
  `sign_raw`, which exists so a canary can prove the domain and key-id bindings
  are load-bearing rather than decorative.

## 0.1.0a8 — 2026-08-02

Eighth alpha. Adds the **receiver-applied-state contract** — the cross-plane
value object a deployment uses to report what it is actually running. No
migration; the kernel head stays `0012`.

### Added
- **`ReceiverAppliedState`** (`dotmac_kernel.licensing`) + `applied_state_payload`
  / `parse_applied_state`, `APPLIED_STATE_SCHEMA`
  (`dotmac-licence-applied-state/1`) and the `UNKNOWN_DIGEST` sentinel.
  Carries the deployment ref, licence id/version/digest, **keyring
  generation**, **applied revocation-list version**, an `observed_at`
  timestamp, and a `report_id` idempotency key (delivery is at-least-once and
  identical content may legitimately repeat — a NEW `report_id` with identical
  content is a new observation, not a replay). Every field is a **claim**:
  authentication and proof happen at the vendor plane, which verifies who sent
  the report and matches the digest against what it issued; the report itself
  proves nothing. `revocation_list_version` of `None` means no list imported —
  deliberately distinct from version 0.

  Both outcomes are first-class: `status="applied"` requires a real committed
  identity (`licence_version >= 1`, a real digest), while `status="rejected"`
  requires a `reason` and stays representable when the envelope never
  validated (`licence_version=0`, `digest=UNKNOWN_DIGEST` — the encoding the
  reference receiver's rejected acknowledgements already carry). The timestamp
  is `observed_at`, not "applied_at", because a rejected attempt applied
  nothing. `.acknowledgement` subsumes the narrower `LicenceAcknowledgement`
  for both statuses, so the existing ack path keeps working unchanged.

  Validation is strict, fail-closed (`MalformedAppliedStateError`) and lives
  in ONE place (`__post_init__`): direct construction and parsing give
  identical guarantees, so a producer can never build-and-serialise a report
  the other plane would reject. Unknown fields are ignored so a newer receiver
  cannot break an older vendor.

  This closes the channel three WS8 gaps depended on: acknowledgements the
  vendor can authenticate, keyring-uptake lag, and revocation-application lag
  — none of which a vendor can infer, because "we published it" says nothing
  about what a deployment holds.

### Changed
- **Dependency floors widened** to `fastapi>=0.111,<0.116`,
  `pydantic>=2.7.4,<3.0`, `pydantic-settings>=2.2,<3.0`, `cryptography>=42`,
  and **`python>=3.11`** (was `>=3.12`). Every floor matches a real consumer
  pin: fastapi 0.111.0 / pydantic 2.7.4 / cryptography 42.0.8 are `dotmac_sub`'s
  production versions, and both products declare `python>=3.11`. Nothing in the
  kernel needs 3.12 (`StrEnum` and `datetime.UTC` are 3.11; no PEP 695
  generics), so the 3.12 floor would have forced an interpreter upgrade in two
  products to consume contracts that do not require one. The previous
  `^0.115`/`^2.9` floors were driven by the kernel's own app/runtime modules —
  which product assemblies' architecture guards forbid them from importing —
  and so excluded dotmac_sub/dotmac_erp (fastapi 0.111.0 / pydantic 2.7.4)
  from consuming contracts that never touch FastAPI. A lowered floor is a
  support claim, so it is proven, not asserted: the required `kernel-floors`
  CI job (`scripts/kernel_floor_check.sh`) installs the built wheel into a
  clean venv with the floor versions pinned exactly and constructs each
  supported contract with no `DATABASE_URL` present. See COMPATIBILITY.md
  "Dependency floors" for the scope of the claim.
- **Optional `cryptography` floor lowered to `>=42`** — every Ed25519 API the
  kernel uses predates 42, and the floor probe signs and verifies a licence and
  a revocation list on 42.0.8
  (dotmac_sub's exact pin); the floor-proof job pins that version.
- **Extras split**: `[testing]` now pulls only `httpx`; `cryptography` moves
  exclusively to `[licensing]`. The ordinary fakes/harness/provisioning kit
  never touches cryptography, and a product consuming only the test kit must
  not inherit the licensing crypto stack. `FakeLicenceSigner` needs
  `[testing,licensing]`.

### Fixed
- **`dotmac_kernel.testing` no longer needs `DATABASE_URL` to import** (a7
  release defect): `harness` imported `dotmac_kernel.deps` at module scope,
  building the SQLAlchemy engine at import time, so even the fakes were
  unreachable without a database. The deps import moved inside
  `assembly_test_client`, the only helper that builds a real app.
- **`dotmac_kernel.profiles` added to `SUPPORTED_MODULES`** (a7 release
  defect): the WS1 registry was exported top-level but its submodule was
  undocumented, making the import path COMPATIBILITY.md documents technically
  unsupported.
- `tests/unit/test_tenant_middleware.py`'s fake ASGI client now sends
  `http.disconnect` after its request message. Starlette 0.37 (the
  fastapi-0.111 floor) awaits the disconnect and raises on a fake that
  replays `http.request` forever — the old fake made the full suite lie at
  the floor. Harness fidelity only; no middleware behavior change.

## 0.1.0a7 — 2026-08-01

Seventh alpha. Adds **WS8 signed-licence verification** — the kernel slice of
signed/versioned licence delivery (design brief:
`docs/superpowers/reviews/2026-08-01-ws8-signed-licence-design.md`). The kernel
**verifies only**: issuance and private-key custody stay in the vendor control
plane; a product data plane verifies a delivered envelope, projects the
verified capabilities into its OWN local WS2 grants, and acknowledges the
applied version + digest. No migration — the kernel head stays `0012` (the
receiver owns its durable applied/revocation state).

### Added
- **WS8 — signed-licence verification** (`dotmac_kernel.licensing`,
  submodule-only). DSSE-style `dotmac-licence-envelope/1` (Ed25519 signatures
  over the exact payload **bytes**; payload parsed only after a signature
  verifies; `payload_digest` = sha256 of those bytes is the replay/ack
  identity). `LicenceKeyRing` with `active`/`retired`/`revoked` rotation
  states (retired still verifies, revoked never does, unknown keys and
  duplicate ids fail closed). `verify_licence(...)` — fail-closed, offline,
  deterministic (injected clock): contractual check order envelope → signature
  → parse → revocation → deployment binding (optional + `require_binding`) →
  validity (`valid`/`in_grace` grace window; absent `expires_at` = perpetual)
  → replay/rollback vs the receiver's `AppliedLicence` (stale version
  rejected; same version+digest = idempotent reapply; same version, different
  digest = hard conflict). `verify_revocation_list(...)` — signed, monotonic
  `dotmac-licence-revocation/1` over the same envelope. Shared
  `LicenceAcknowledgement` value object; `LicenceError` subclass names are the
  stable rejection reasons.
- **Test signer** (`dotmac_kernel.testing.licensing.FakeLicenceSigner`) —
  ephemeral, per-instance, in-memory Ed25519 signer for vendor-plane and
  product tests; the only private key anywhere in the kernel.
- **`licensing` extra** — `pip install dotmac-kernel[licensing]` pulls
  `cryptography`; the module imports it lazily, so everything but signature
  verification works without it and verification without it raises
  `VerificationUnavailableError` (fail closed). The `testing` extra now also
  includes `cryptography` for the fake signer.

### Fixed
- `COMPATIBILITY.md`/`README.md` no longer hardcode a "current version" (both
  had drifted, still claiming `0.1.0a1`); they now point at `pyproject.toml` /
  this changelog.

## 0.1.0a6 — 2026-07-31

Sixth alpha. Adds the **platform outbox + platform relay** — the tenant-free peer
of the tenant outbox/relay, so a platform-scoped owner (e.g. a vendor
ContractService) can emit a durable control-plane event ATOMICALLY with its state
change and have it delivered out-of-band. A SEPARATE table and a SEPARATE
dispatcher role; the a5 leasing/backoff/dead-letter engine is reused, never
combined with the tenant table. Advances the kernel migration head to `0012`.

### Added
- **Platform outbox storage + write side** (`dotmac_kernel.messaging`).
  `PlatformOutboxEvent` — a PLATFORM catalog table (**no `tenant_id`, no tenant FK,
  no RLS**; GRANTed to `platform_api`/`app_admin`, REVOKEd from `app_user`) carrying
  the relay lease columns. `enqueue_platform_event(db, *, event_type, payload,
  correlation_id)` flushes a `pending` row into the caller's platform transaction —
  the same atomic guarantee as `enqueue_event`, tenant-free.
- **Platform relay security + functions** (kernel migration `0012`). A dedicated
  **`platform_outbox_dispatcher`** role (LOGIN, **not** BYPASSRLS/superuser, **no
  table privilege**), DISTINCT from both `platform_api` and the tenant
  `outbox_dispatcher`, may only `EXECUTE` two hardened, schema-qualified
  `SECURITY DEFINER` functions owned by `app_admin` — `claim_platform_outbox_batch`
  (atomic `FOR UPDATE SKIP LOCKED` claim incl. stale-lease reclaim) and
  `settle_platform_outbox_event`.
- **Platform relay behavior** (`dotmac_kernel.messaging.platform_relay`). Typed
  `claim_platform_batch` / `record_success` / `record_failure` and
  `ClaimedPlatformEvent` (no `tenant_id`). REUSES the tenant relay engine —
  `RelayPolicy`, `FailureOutcome`, and the backoff policy are imported, not
  duplicated.
- **Platform relay worker** (`dotmac_kernel.messaging.platform_worker`). Strict
  connection separation adapted to the platform plane: the `platform_outbox_dispatcher`
  connection only claims/settles; delivery runs on a SEPARATE `platform_api`
  session (the identity `process_once_platform` consumers use) with NO tenant
  context. `PlatformDeliveryTransport` protocol + `LoggingPlatformTransport`;
  `run_once`/`run_forever`; `scripts/run_platform_relay.py` entrypoint. At-least-once
  with one active claim per lease; consumers dedupe via `process_once_platform`.

## 0.1.0a5 — 2026-07-31

Fifth alpha. Completes **WS3 slice 2 — the outbox relay**: the leasing
schema + `outbox_dispatcher` security boundary (SECURITY DEFINER claim/settle,
EXECUTE-only), the typed relay behavior (claim/success/failure + retry/backoff/
dead-letter), and the polling worker (strict dispatcher/tenant connection
separation, clean shutdown). Advances the kernel migration head to `0011`.

### Added
- **WS3 relay leasing schema + security** (slice 2, PR 1; kernel migration
  `0011`). `outbox_events` gains lease columns (`leased_by`/`leased_at`) + a
  stale-lease index and the `OutboxStatus` vocabulary gains `claimed`/`dead`. A
  dedicated **`outbox_dispatcher`** role (LOGIN, **not** BYPASSRLS/superuser, **no
  table privilege**) may only `EXECUTE` two hardened, schema-qualified
  `SECURITY DEFINER` functions owned by `app_admin` — `claim_outbox_batch`
  (atomic `FOR UPDATE SKIP LOCKED` claim incl. stale-lease reclaim) and
  `settle_outbox_event` (records an outcome only for a row the caller holds a live
  lease on). The dispatcher's cross-tenant reach is confined to those two
  functions; a direct table read/write is `permission denied`.
- **WS3 relay behavior** (slice 2, PR 2; `dotmac_kernel.messaging.relay`). Typed
  operations over the claim/settle functions: `claim_batch` (leases a batch as
  `ClaimedEvent`s, each carrying `tenant_id`), `record_success` (→ `sent`), and
  `record_failure` (increments attempts, then backs off `pending` or dead-letters
  `dead` at `max_attempts`) — the retry/backoff/dead-letter **policy**
  (`RelayPolicy`) lives here; the SQL functions stay mechanical. Receives a
  dispatcher-bound `Session` and only executes (the worker owns the transaction).
  At-least-once, one active claim per lease.
- **WS3 relay worker** (slice 2, PR 3; `dotmac_kernel.messaging.worker` +
  `scripts/run_relay.py`). The separate polling process: `run_once`/`run_forever`
  claim a batch and deliver each event through a `DeliveryTransport` (Protocol;
  `LoggingTransport` is a reference). **Strict connection separation** — the
  dispatcher connection only claims/settles; each delivery's product reads use a
  **separate tenant-scoped connection** whose RLS context is restored to the
  event's own tenant. Clean SIGTERM/SIGINT shutdown. The worker module receives
  session factories and never builds an engine (the entrypoint script does).

Fourth alpha. Adds WS2 tenant entitlements (the data-plane's grant store +
explainable evaluator). Advances the kernel migration head to `0010`.

### Added
- **WS2 — tenant entitlements** (`dotmac_kernel.entitlements`). The data-plane's
  single entitlement authority: `TenantEntitlementGrant` (tenant-scoped,
  RLS-protected; kernel migration `0010`) is the grant store a commercial
  allocation projects into; `grant_entitlement(...)` writes a grant and REQUIRES
  the capability code be **declared** (WS1 — validated against a
  `CapabilityCatalogue`, never invented by a row); `is_entitled(...)` is the
  explainable, purely-local evaluator (`EntitlementDecision` with a stable
  `reason`) — it never calls a payment/licence provider. Allocation (what a tenant
  is entitled to) stays vendor-owned; this is only evaluation (whether a request
  is allowed). No parallel `tenant_module_entitlements` table.
- Kernel migration head advanced to `0010_tenant_entitlements`; the assembly
  lineage (`a001`) still pins an older head, so a fully-migrated database now
  reports `{0010, a001}`.

## 0.1.0a3 — 2026-07-31

Third alpha. Adds the WS1 capability catalogue + deployment-profile registry
(pure in-memory contracts). Additive over `0.1.0a2` — no breaking changes, no new
migrations (the kernel head stays `0009`).

### Added
- **WS1 — capability catalogue + deployment-profile registry** (pure, in-memory
  code contracts; no database, no fleet state). They *describe*, never *grant* or
  *deploy*.
  - `dotmac_kernel.capabilities` — `CapabilityCatalogue.from_manifests(...)` over
    a module's declared `FeatureManifest.capabilities` codes (e.g.
    `"inventory.use"`); `is_declared`/`require`/`owner`/`codes`. Fails closed on a
    duplicate code. A capability code may only be *referenced* by a grant/profile,
    never invented outside a manifest — the catalogue does not grant entitlement.
  - `dotmac_kernel.profiles` — `DeploymentProfileSpec` (frozen, **versioned**
    declaration over independent axes: required/forbidden modules, one provider
    per seam, locale/currency/legal/residency) + `DeploymentProfileRegistry`
    (unique `code`, `is_valid_code`, deterministic fail-closed `validate(...)`
    returning a `ProfileValidationReport.render()`). `(code, version)` is the
    stable identifier; the effective set changes only via an explicit version
    bump. A profile describes desired composition, not a fleet deployment.
  - New optional `FeatureManifest.capabilities` field (defaults `()`), the single
    declaration point for capability codes — forward-compatible with the eventual
    `ModuleManifest` expansion.

## 0.1.0a2 — 2026-07-30

Second alpha. Adds exact money/FX value objects and platform-scoped audit +
idempotency primitives, corrects the vendored font weights, and advances the
kernel migration head to `0009`. Additive over `0.1.0a1` — no breaking changes
to the `0.1.0a1` public surface.

### Fixed
- **Vendored font weights are now the real distinct weights.** Every Outfit and
  Plus Jakarta Sans weight had shipped as a byte-for-byte copy of the 400 file,
  so bold/semibold text silently rendered at weight 400. Re-vendored per-weight
  `woff2` (Latin subset, from `@fontsource`) for Outfit 400–800 and Plus Jakarta
  Sans 400–700. `tests/architecture/test_vendored_fonts.py` guards against
  byte-identical weights recurring, and the release inspection no longer needs to
  ignore the `check-wheel-contents` duplicate-file warning. (Latin subset covers
  the admin portal; extended glyphs such as ₦ via `latin-ext` are a follow-up if
  UI review needs them.)

### Added
- **`dotmac_kernel.money`** — exact money + FX primitives (WS4). `Money`
  (currency + quantized `Decimal`, never `float`; add/subtract/multiply,
  comparison, and `allocate`/`split` that distribute the rounding remainder so
  parts sum back exactly), `Currency` (ISO-4217 code + minor units) with a small
  registry + `currency(code)` lookup, and `ExchangeRate` (immutable, timestamped,
  sourced snapshot; `convert` applies it with explicit rounding). Pure values —
  import-safe and re-exported at the top level.
- **`dotmac_kernel.messaging`** — transactional outbox/inbox + idempotent command
  envelope (WS3, slice 1). `CommandEnvelope` + `process_once` process a command
  at most once per `(tenant_id, command_id)` (the `inbox_records` ledger replays
  a duplicate's result); `enqueue_event` writes an `outbox_events` row in the
  caller's transaction so an event is persisted iff the state change commits.
  Both tables are tenant-scoped with RLS (kernel migration `0008`). Submodule-only
  (pulls in the DB transaction authority). The outbox relay/dispatcher is a
  planned slice 2.
- **Platform-scoped audit + idempotency** — the platform-level counterparts to
  the tenant-scoped audit/inbox, for platform actors operating on platform-level
  resources (no tenant context): `write_platform_audit_event` +
  `PlatformAuditEvent` (top-level, import-safe) record a platform audit trail
  keyed to a `PlatformAdmin`; `dotmac_kernel.messaging.process_once_platform` +
  `PlatformInboxRecord` process a platform command at most once per `command_id`
  ALONE (globally unique, not per-tenant). Both back onto PLATFORM catalog tables
  (kernel migration `0009`): no `tenant_id`, no RLS, GRANTed to
  `platform_api`/`app_admin` and REVOKEd from `app_user`. Enables a
  platform-level assembly (e.g. the vendor control plane) to get the same
  idempotent-command + audit guarantees the tenant surface already has.
- Kernel migration head advanced to `0009_platform_audit_inbox`; the assembly
  lineage (`a001`) pins an older kernel head, so a fully-migrated database reports
  two lineage heads (`{0009, a001}`) and the assembly rollback stamp targets
  `assembly@base` (branch-aware) rather than `kernel@head`.

## 0.1.0a1 — 2026-07-30

First published release — the **alpha** of the DotMac platform kernel extracted
from the reference assembly (`dotmac_starter_mt`). `pip install --pre
dotmac-kernel` (prerelease; `pip` ignores it without `--pre`).

This is a prerelease of a **not-yet-stable** public API. It exists to prove the
real publish/consume path end-to-end (the reference repo is its own first
consumer) and to unblock downstream adoption against a pinned artifact.

### Public surface (see `COMPATIBILITY.md` for the authoritative list)

- **App composition** — `ProductAssemblySpec` (frozen) + `create_app(spec) ->
  FastAPI` (`dotmac_kernel.app_factory`, re-exported lazily at top level so
  `import dotmac_kernel` stays DB-free). A product assembles a pinned kernel +
  its own feature modules/branding/providers instead of forking kernel files.
- **Multi-tenant foundation** — config (`Settings`/`validate_settings`), the RLS
  `db` transaction authority (`get_db`/`get_platform_db`/`conflict_savepoint`),
  identity/tenancy models (`Party`/`Tenant`/`Role`/`AuthSession`/
  `UserCredential`/…), platform-actor catalog (`PlatformAdmin`/`PlatformSession`),
  route guards (`deps`/`web_deps`), the middleware stack (CSRF, tenant resolver,
  rate limit, security headers, observability), errors, audit write-side, CRUD,
  templating, settings resolver/admin, and the features registry.
- **Provisioning provider contract** — `dotmac_kernel.providers.provisioning`: a
  product-neutral `ProvisioningProvider` Protocol (`plan`/`apply`/`observe`/
  `cancel`) with typed frozen results, a status vocabulary, and a stable
  retryable/terminal error hierarchy. A contract, not a runner — concrete
  providers live outside the kernel.
- **Testing kit** — `dotmac_kernel.testing` (supported public API; HTTP helper
  behind the `testing` extra): `create_test_engine`/`isolated_session`/
  `assembly_test_client`, deterministic fakes (`FakeClock`, `FakeSeeder`,
  `InMemoryRateLimitStore`, `fake_branding`), and `FakeProvisioningProvider` +
  `check_provisioning_provider_contract` (the reusable provider-conformance suite).

### Packaging

- src layout (`src/dotmac_kernel/`), `poetry-core` build backend, Python
  `>=3.12,<3.14`.
- Runtime deps: `fastapi`, `sqlalchemy`, `pydantic[email]`, `pydantic-settings`,
  `jinja2`, `argon2-cffi`. The `email` extra is required — the public
  `create_app` mounts `platform_auth`'s `EmailStr` field. `psycopg` (DB driver)
  and `uvicorn` are deliberately consumer/deploy-supplied, not kernel deps.
- Optional `testing` extra adds `httpx` for `assembly_test_client`.
- Ships templates, static (incl. vendored fonts and the compiled
  `static/css/main.css`), and the kernel base Alembic migrations (`0001`–`0007`)
  as package data, resolved by package path — never CWD.
- Governance: `COMPATIBILITY.md` + `SUPPORTED_MODULES`/`INTERNAL_MODULES` +
  per-module `__all__` define the supported surface; an external `consumer-boot`
  proof installs the wheel into a clean venv and boots a public-imports-only
  consumer.
