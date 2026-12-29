# dotmac-surveys

`dotmac-surveys` owns reusable tenant feedback mechanics: typed survey
definitions, lifecycle, invitations, response evidence, rating/NPS validation,
and rebuildable aggregates.

It deliberately does not own the ticket, work order, service, conversation or
employee state that makes feedback eligible. Adopters pass opaque recipient,
source-event and subject references after their local owner decides eligibility.
Delivery remains in the adopter's outbox/Integrator path, and business
consequences remain with the subject owner.

The first package version is tenant-only and owns three tables in
`mod_surveys`. Services mutate and flush inside the caller's transaction; they
never commit, roll back or perform network I/O. See
[`ADR-0053`](../../docs/adr/0053-surveys-own-feedback-evidence-not-subject-consequences.md)
and the [product-first inventory](../../docs/inventories/surveys-sources.md).

## Native computation candidate

The unreleased `0.2.0a1` candidate batches answer validation and rating/NPS
cohort arithmetic in a private Rust extension. Python retains Unicode and value
conversion/comparison semantics, ordered Decimal signal replay, and persistence
and lifecycle decisions. Source builds require Rust 1.90.0, a C compiler and
make. The source archive embeds the canonical arithmetic crate, checksum-pinned
libmpdec source and BSD license. Hosted qualification and publication remain
separate.

## Ratings

`ask_rating`, `answer_rating`, `withdraw_rating`, `expire_due`, `import_rating`
and the `rating_*` reads keep one store of ratings for any number of sources
(for example a ticket, a conversation or a visit). The subject owner decides
when to ask and passes opaque ids and the names to keep; the tenant's rating
settings (`save_rating_settings`) say which source names are on, the scale, what
counts as positive, whether comments are taken and when a request expires.
Links are stored as a digest only (`issue_rating_link` returns the token once).
Commands flush and never commit; the caller must check permissions first.

The scale is a setting from 2 to 5; 5 is the cap because the released response
check bounds a rating to 1 through 5. Reports group by team, by who or what was
rated (`rated_kind` and `rated_id`, opaque), by the code the request was asked
with (`asked_via`, never interpreted or sent here), by source and by month. The
month reads take a time zone name and use UTC when none is given.

Settings never move a past answer: a request keeps the scale and the "positive
from" line it was asked under (`scale_at_ask`, `positive_from_at_ask`), answers
are judged by those, and an import keeps the lines it brings (or the day's
settings). A rating is a whole number; 4.5 is refused, not rounded. A cycle is
asked once whatever became of the request: a withdrawn or expired request still
holds its cycle, so asking it again gives `None`; a reopened ticket is a new
cycle with a new `cycle_key`. `by_ref` (kept as `submitted_by`) says who
answered, as the owner's opaque reference. Downgrading `sv_0002` is refused
while any rating, request, rating survey or saved rating setting exists.

`answer_rating` by subject does not check who is answering. The application
must prove that the person answering is the customer on the request (or staff
acting for them) before it calls the command; only the link token proves
itself.
