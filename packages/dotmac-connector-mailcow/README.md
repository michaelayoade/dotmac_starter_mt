# dotmac-connector-mailcow

Mailboxes on a Mailcow server (`mail.account.v1`). On the connections page: the
server's `https://` address, the mail domain, the quota, and an API key.

**The key.** Mailcow has no key for one domain: this key can set the password of
every mailbox on the server. Make a key only for this connection and allow only
this application's address on the server. So the connector is the fence:

- only the calls below; only the connection's domain;
- before a password or a suspend it reads the mailbox and asks for this
  application's mark (a tag) on it; an existing mailbox or alias is never taken
  over;
- `postmaster`, `hostmaster`, `webmaster`, `admin`, `administrator`, `abuse`,
  `security` and `root` are never made;
- nothing is deleted.

| Act | Calls |
|---|---|
| make | `get/mailbox`, `get/alias/all`, `add/mailbox` (`edit/mailbox` to open its own closed one) |
| first password | `get/mailbox`, `edit/mailbox` with the password only |
| suspend | `get/mailbox`, `edit/mailbox` with `active: 0` |

The password given at "make" is random, made here and forgotten.

## Not proven: tried on no server

The call shapes follow ERP's client and Mailcow's published API as remembered,
not as read from a running server. Before the switch goes on anywhere, one trial
on a real server must show:

1. a tag set at `add/mailbox` is read back by `get/mailbox` (without it no
   password is set and nothing is suspended);
2. the words and shape of a refusal;
3. that `active: 0` stops web mail, IMAP, POP, SMTP and app passwords;
4. what happens to a session already open;
5. that a forwarding rule the person made themselves stops forwarding.
