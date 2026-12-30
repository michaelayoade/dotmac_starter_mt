# Changelog

## The need of the settings is said (unreleased, not run)

- D-2590: no_0007 reads `domain_settings`; it and the manifest now say
  `tenant_settings.v1`.

## 0.1.0a2 — unreleased

- A watched device's up and down history has one reader.
- A watched device's page shows its up and down times, readings and hourly figures.
- Offered from a network device's own record (not tested).
- Devices others read keep up and down history too; how long it is kept is a setting (not tested).
- Up and down records are kept by their own setting (start 730 days, never under 400), not with the hourly readings; a device's newest record always stays (not tested).
- A device that never answered says so and raises no alarm or outage (no_0006; not tested).
- A list of single readings, and others' readings are kept in it (not tested).

- Serious alarms are offered to network assurance as proposed outages (not tested).

- Troubles other modules report are told to the administrators unless another role is set; the settings page warns when none is (not tested).

- Troubles other modules report are told to the role set for them; none by default (not tested).

- Point `network_observability.troubles`: what another module says is failing far more than usual gets an alarm, closed when it stops.

- A rule may tell a role or team of a new alarm, again by escalation level while nobody takes it, and once when it is over; off at the start (not tested).

- A "does not answer" alarm hangs under that of the only device it is reached through, while that one is down (not tested).

- Alerts have screens drawn from their definition, with close (bulk).
- Devices are watched once switched on; a job reads them through
  `network_observability.reader`, at most a set number a run; alarm rules open
  one alert per device and rule; old readings become hourly lines (`no_0002`).

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `bfc112fc` by release run
`32481780511`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

- Adds the tenant-only `mod_netobs` lineage (`no` revision prefix).
- Owns typed network observations, measurements, availability facts, alert
  evidence and rebuildable health projections.
- Exposes `versions_dir()` as the public installed-lineage locator.
