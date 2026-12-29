# dotmac-connector-app-feed

Reads another Dotmac application's change list, one page per poll (POLL mode,
capability `app.feed.changes.v1`). The page format is `dotmac_integration.app_feed`.

Every connection is `dotmac_integration.checked_connection`: the address is
inside the connection's network targets, the certificate is checked against the
name, no redirect or proxy, one time limit and a maximum size.

Everything about the other application comes from the connection: its network
targets, the sealed `app_feed_key`, and the revision's `address`, `port`
and `source_application`. It is read over https. Plain http is used only when
`ENVIRONMENT` states development and the address is this computer. The list is the polling job: the job key is the
resource name, so one connection carries several lists, each with its own cursor,
backoff and failures. A page with more behind it is reported as `has_more`.

The integrator records the whole page and the cursor in one transaction. Any
refusal raises, so nothing is recorded and the cursor stays where it was.

| Verdict (exception) | When |
|---|---|
| `FeedTryAgain` | timeout, not reachable, cut-off page, 408, 429, 5xx |
| `FeedStop` | a wrong or unknown certificate, 401, 403, 404, a redirect, another application or resource, unknown field or format |
| `FeedNeedsPerson` | cursor stands still or goes back, an item twice, too large, any other refusal |

A page with records is always taken in and the cursor moves on. An empty page
whose `horizon` is further behind than the list's flow setting allows (default 15
minutes; the engine hands it over, a configuration never holds it)
has a save over there that is not finishing: the poll fails with
`FeedSourceUnfinished` (`source_save_unfinished`), is retried as usual, and the
cursor stays. It recovers by itself once the save ends. The two hosts' times are
compared, so their clocks must agree to within that.

Known limits:

- The engine retries every failure with backoff and records only the exception's
  type name: `FeedStop` and `FeedNeedsPerson` do not yet pause the connection.
- A page whose `fence` is not `complete` is refused: the publisher could not see
  every open save.
