# dotmac-connector-freeradius

FreeRADIUS SQL projection, observation polling and CoA/Disconnect connector
for the independently deployed Dotmac Integrator. It implements, over
SPI >=1.7,<2.0:

| capability | mode | what it does |
|---|---|---|
| `network.access_projection.v2` | PROVISION | renders one login's `radcheck`/`radreply`/`radusergroup` rows and writes only logins marked as Starter's, in one target transaction, then verifies by read-back |
| `network.access_observation.v2` | POLL | cursors `radpostauth` + `radacct` into provider-neutral authentication/accounting observations |
| `network.session_disconnect.v2` | PROVISION | one RFC 5176 Disconnect-Request to one NAS endpoint inside the installation's bound fleet targets |

It owns no database, no access decision and no credential. For an enabled
login it fetches the secret exactly once per apply through the credential
owner's fetch port (bound by the assembly; the shipped default refuses
loudly), uses it in memory to render the password row, and never persists,
logs or echoes it. Desired state, policy and attribute values arrive in the
step input Sub authored; rendering those into Mikrotik/FreeRADIUS rows —
byte-identical to Sub's incumbent writer — is this connector's one job.

`subject_ref` in emitted observations is the RADIUS login, the only subject
identity the wire carries. Translating login to service-instance subject is
the receiving composition's job; this connector never invents one.

Release eligibility is supply-only: `.github/release-connectors.json` permits
publication through the protected connector workflow after
`dotmac-integration-v0.1.0a20` is tagged. That release carries SPI 1.7 and
`ig_0017`; published a19 cannot supply them. Eligibility does not mean a1
has been published: the publication ledger retains it until the release
record is merged. Exact Integrator pins follow the connector tag.

Publication and pinning prepare the subsequent live-data shadow. They do
not authorize activation. Enabled applies still require the assembly-bound
single-use secret-fetch endpoint; the shipped default refuses. Live
FreeRADIUS/NAS shadow parity, enumerating `TEST_RADIUS_*` logins for
retirement at cutover, and the single-writer flip with incumbent retirement
remain required inside the separately authorized `network-suite-v1` cutover.

## The mark: whose a login is

Made once on the sign-in server, by whoever sets it up:

```sql
CREATE TABLE dotmac_login_owner (
    username varchar(253) PRIMARY KEY,
    owner varchar(32) NOT NULL,
    login_id varchar(80) NOT NULL,
    row_mac varchar(64) NOT NULL
);
```

No mark means another program's login: nothing is written. That program must
leave marked logins alone at every place it writes or deletes, and takes the
advisory lock 3281601275 for its own writes. Set `unmarked_logins` to `free`
only where nothing else writes the server. Secrets: `freeradius_dsn` (a server
on another machine only with `sslmode=verify-full` or `verify-ca`) and
`row_key`, a long random value.

## Other servers and giving back

Where the other writer keeps more than one server, name the others in the secret
`other_dsns` (one address a line, read only), or say `only_server` in the
configuration where there is none. A login standing on another server is not
taken over. `projection.give_back` removes the marks and writes no row.
