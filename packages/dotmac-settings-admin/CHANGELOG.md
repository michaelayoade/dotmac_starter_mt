# Changelog - dotmac-settings-admin

## The history says who by name (unreleased, not tested)

- "Who" shows the person's name, looked up when read; a key says "API key". The
  Who filter and the search take a name. Not for apps with their own people.

## Fifty more settings that check their saver (unreleased, not tested)

- **Narrows:** 50 more settings guard whoever saves their page; the act each
  setting checks is declared (`SettingsField.checks`) and compared with the roles
  by `scripts/nobody_can.py` (D-2072).

## Who may change a field sees it; an approver decides any proposal (unreleased, not tested)

- **Widens:** a field that guards its saver, or names its own manage right and no
  read right, is also seen (page, API, export, history) with its change right, and
  its page opens for that field alone (D-2034).
- **Widens:** `settings_admin.approve` sees and decides every waiting proposal
  but one's own, with the value now and the proposed one (D-2035). Writing a
  setting directly asks its own right, as before.
- "Use the default" without the right to approve redraws the page with the notice.

## Who sees Save on a settings page can save it (unreleased, not tested)

- **Widens:** saving a settings page and opening a field's history ask for the
  page's own rights, no longer for `settings_admin.read` as well (D-2024).
- A posted setting that isn't on the page, or isn't seen, refuses the save.
- A secret's history says Set or Not set.
- A field that guards its saver is changed with `settings_admin.manage`, and a
  box somebody may not change is drawn shut (D-2032). "Use the default" takes a
  secret out instead of keeping an empty one (D-2033).

## The start stores no default (unreleased, not tested)

- `seed.seed_platform_defaults` is gone; `seed.clear_stored_defaults` removes the platform rows earlier starts wrote, never a saved value, a secret, a command's setting, a module's switch or an organisation's row (D-1667).
- A removal after which something else holds is a warning in the log, with the setting and both values.

## Words for a restore settled and still paused (unreleased, not tested)

- The history names the first save of a confirm.

## Two server commands have words in the history (unreleased, not tested)

- Sealed values written by a server command, and a confirmed restore.

## Unreleased

- A setting with choices is drawn as a choice; a stored value that is none of
  them reads "not found, choose one" (not tested).
- A record's History section is filled also where the application has its own sign-in
  (D-1499; not tested).
- New right `audit_history.read_record`, "Read the history on a record's own page":
  `audit_history.read` opens it, so who holds the History page keeps the section.
  The section is for staff's pages only (D-1468; not tested).
- **Narrows:** the History page, one entry and a record's own section say each
  field as the file does: a field with a right the reader lacks is left out, and
  a stored column the record's page and list don't have reads "changed". In a
  record's section, a type nothing serves reads "changed" for every field
  (D-1477; not tested).
- **Widens, by name:** a super administrator is shown every line of the history,
  also what a module hides from a person (in performance: the lines of feedback
  about oneself). A record written without a name has no line for anybody.
- **Narrows what the change history shows:** a line is shown only to who may read
  that kind of record and that record. Removed records and types nothing defines
  (older sources mostly) need the new `audit_history.read_gone` (administrators).
  `read_page` and `read_record` take a `reader` (`history_reader`) (not tested).
- A mask or an already sealed value is refused as a secret, not saved (not tested).
- Company currency on the Time and formats page.

## 0.1.0a1 - unreleased

- The "Lists and exports" page holds the three action settings of lists.
- Default date formats are `%d %b %Y` and `%d %b %Y %H:%M` (23 Dec 2026).
- Change history (`dotmac_settings_admin.history.module`, its own module): the
  audit and an app's registered older entries in one list, redacted by the column
  declarations, behind `audit_history.read`. Needs the kernel's signed-in person
  only, and `dotmac-ui`.
- The `branding.ui_branding` setting is no longer declared, so no editor offers
  a value that a brand source ignores. Stored rows stay;
  `scripts/move_ui_branding_to_brand_profiles.py` carries them over.

- A Maps settings page for the tenant's `map.*` settings.
Source only; no release is requested by this change.

- New stateless package promoted from the reference app's `settings` feature
  (`app/features/settings`, deleted in the same change).
- Contract-2 manifest: surface `staff` on `staff_admin`, `api_routers`, permissions
  `settings_admin.read|manage|approve`, audit actions `settings_admin.*`, domains
  `branding`, `display`, `organisation`, `settings_admin`, and the platform-default seed.
- Actor and reason required on every write; undeclared keys refused; restore is a new
  audited write; secrets only ever set/unset; export omits secrets; import preview with
  a drift digest; optional maker-checker (default OFF).

### JSON API contract change (reference app only)

The `/settings` API moved with the feature and is NOT backward compatible: every
write needs a `reason` in the body; `PUT` returns `{applied, proposal_id, setting}`
(the old flat setting is under `setting`); a secret reports `is_set` with no
`value`; and the audit action `settings.update` became
`settings_admin.setting.update`. Acceptable here because the reference app is the
only consumer; an adopter composing this module gets the new contract from day one.

### Review round (architect, 2026-11-25)

- Maker-checker proposals are serialised per tenant with `pg_advisory_xact_lock`; a
  staged value is refused if the spec has since become secret; the approver sees the
  proposed value beside the current one (non-secret only); `pending_changes` is
  `inherits=False`.
- `list_history` shows no values and is never restorable for a secret spec.
- A validation failure on a secret spec is generic and never echoes the input.
- `may_approve` is a required keyword on every public write function.
- The platform-default seed is no longer on the manifest; the reference assembly
  binds it in `startup_hooks` (gated on `SEED_ON_STARTUP`).

### Deferred

- Feature-flag writes (read-only page now): the kernel has no flag-override writer.
- Integrations hub index: needs the application-directory contract.
- Registering the surface with the lane A `surface_selection` and running the lane A
  conformance kit over this module (TODO markers in `tests/architecture/test_settings_admin_module.py`).
- A dedicated `settings` navigation region: the entry link lives in `primary` for now.
