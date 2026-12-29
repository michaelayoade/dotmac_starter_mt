# Changelog

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: not_coming_back,
  retire, retire_ont. In a company ahead of world time, between midnight and
  one o'clock: a date of today is taken where it was refused as later than
  today (wider), and what ended yesterday counts as ended (narrower). Stored
  moments and days already stored stay as they are.

## Searches by a service's keys (unreleased, not tested)

- The customer search by serial number moved to services: `services_by_serial` and `RIGHT` are given by `dotmac_pon_access`; the module no longer needs services or customers (not tested).

## "Not coming back" for whoever hands devices over (unreleased, not tested)

D-1348: no right of Stock's is asked; the serial number is closed on the ground `pon_access.not_coming_back`. Nothing is written off.

## An answer shown first can be confirmed (unreleased, not tested)

- D-1475: "Give to a service" can be confirmed.

## Unreleased (not tested)

- Giving shows whose service it is; a visit of another service is refused.
- "Give to a service" on a customer device: the first device of a service (D-1436; event `pon_access.customer_device.given.v1`).
- D-1331: with the fibre records composed, a PON port is not registered on a cable end that isn't in them; the fibre records answer the new call `named` (not tested).
- D-1343: unscrapping a device whose port is retired says to bring the port back first (not tested).
- Needs kernel 0.1.0a115: its definitions and pages use parts first in that kernel; `conflict_savepoint` comes from `dotmac_kernel.transactions` (not tested).
- A retired OLT or PON port can be brought back; a device in our hands can be marked scrapped, and unmarked (D-703; not tested).
- A device not received back is not scrapped; it can be recorded as lost (D-851; not tested).
- A retired OLT or PON port can be brought back; a device in our hands can be marked scrapped, and unmarked (D-703; not tested).
- Needs kernel 0.1.0a115: its definitions and pages use parts first in that kernel; `conflict_savepoint` comes from `dotmac_kernel.transactions` (not tested).
- A PON port's cable end is looked up, not picked from a cut-off list.
- Says which customer devices were up at the last reading (not tested).
- A PON port's cable end is chosen by id from the fibre records; typed text stays and shows (pn_0008; not tested).
- Taking a device back, or correcting whose it is, no longer deletes what was set on it: the record stays, dated and under the customer's name (pn_0007).
- A device records the done visit that used its serial number, also one recorded
  after the visit (`pon_access.visits`).
- A fibre end named on an outage reaches the devices on the PON port that ends there (not tested).
- The point a device's keeper answers is split: what is true about a returned device (`pon_access.hand_over`) apart from what a person has done to it (`pon_access.device_actions`), so the first can be asked while the keeper is switched off (D-462; not tested).

- A device's keeper and the hand-out check are asked while their modules are switched off (D-462; not tested).
- A fibre end named on an outage reaches the devices on the PON port that ends there (not tested).
- The point a device's keeper answers is split: what is true about a returned device (`pon_access.hand_over`) apart from what a person has done to it (`pon_access.device_actions`), so the first can be asked while the keeper is switched off (D-462; not tested).
- A device records the done visit that used its serial number, also one recorded
  after the visit (`pon_access.visits`).
- Signal levels are handed to monitoring for their history (not tested).

- A swapped device gets the customer's Wi-Fi name and key; an outage can name an OLT or a port (not tested).

- Keeps the last signal reading of each customer device for the alarms (not tested).

- 'Received back' can take the device into stock in the same save, where a stock module answers `pon_access.device_stock` and the person may book stock.

- Says by event when a customer's device is swapped or taken off a service. Devices still out after their service ended are listed with since when (pn_0006).

- OLTs and PON ports can be retired with a day (pn_0005); a port with a device on it is refused.

- A registered ONT is proposed as fed by its OLT (not tested).

- ONTs an OLT has found and not registered are listed and admitted from the
  list (`pn_0004`).
- A visit and an order list the customer devices given on them; a swap can name
  its visit.
- Look now, restart and factory reset on the customer device record.
- A customer device names the visit or order it was given on (`pn_0003`).
- Swap a customer's device for another by its serial number.
- New check point `pon_access.may_hand_out`, so that stock can refuse a serial
  number still in the store.
- Customer devices: take off service, received back (also for many at once), correct the assignment, looked at and reset, under ``pon_access.customer_device.hand_over``. ``customer_account_id`` is no longer passed in.
- Taking off service, receiving back and correcting a wrong assignment are three commands; what keeps a device's settings is reached at `pon_access.hand_over`, and a customer device with no customer is not sent to (not tested).
- Take a device back or replace it; a device not yet cleared is not assigned. The application must say how a device is cleared (`install_hand_over`) (not tested).

- Routers and radios at customers beside ONTs; OLTs and PON ports listed; forms through the module's commands (not tested).
- List and record pages from definitions of its tables; read and change rights.

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `bfc112fc` by release run
`32482755879`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

- Adds the tenant-only `mod_pon` lineage (`pn` revision prefix).
- Owns provider-neutral OLT/ONT/PON inventory, admission, assignment,
  commissioning, desired service state, observations, backup evidence and
  reconciliation.
- Exposes `versions_dir()` as the public installed-lineage locator.
