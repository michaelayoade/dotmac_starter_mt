"""Books that begin later than the work: what the cases of kept bookings stand on.

An expense-like document (owner "expenses"): a claim puts a cost and a debt in the
books, a payment takes the debt off by naming the claim it pays. The entries are
said here as such a module says them; the ledger, its commands, the opening
balances and "Book what was kept" are the product's own. While Accounting is off
the keeper is bound, as an application without it does.

Days are of last month, so every one is over; amounts are thousands.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from dotmac_accounting.ledger import own_ledger
from dotmac_accounting.models import (
    FiscalPeriod,
    JournalEntry,
    OpeningSet,
    metadata_table,
)
from dotmac_accounting.used_accounts import _kept_as
from dotmac_kernel import booking
from dotmac_kernel.audit_record import _steps_by_action
from dotmac_kernel.booking import Entry, Line
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.commands import planted
from sqlalchemy import select

from tests.database_cases.shared import every_right
from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CONTROLLER

OWNER = "expenses"
CLAIM, PAYMENT = "claim", "claim_payment"
#: Who presses "Book what was kept".
PRESSER = CONTROLLER | {"accounting.settings.manage"}
AMOUNT = Decimal("25000")


def last_month(number: int) -> date:
    """That day of the month before this one."""
    first = datetime.now(UTC).date().replace(day=1)
    return (first - timedelta(days=1)).replace(day=number)


@contextmanager
def posting() -> Iterator[None]:
    """A command's save with the entry's own actions open, as the road has it."""
    entry = [metadata_table("journal_entries")]
    with booking.command_running(), _steps_by_action(entry, entry):
        yield


def draft_opening(
    cast: Cast,
    held: Held,
    key: str,
    name: str,
    day: date,
    rows: tuple[tuple[str, str, str], ...],
    *,
    currency: str = "NGN",
    rate: str = "",
) -> None:
    """A set of opening balances by its pages; each row an account's id, debit and
    credit."""
    with cast.staff(every_right(cast), frozenset()) as ctx:
        make(
            ctx,
            held,
            f"{key}:{name}",
            name,
            "opening_set",
            given={
                "account_set": name,
                "as_of": day.isoformat(),
                "currency_code": currency,
                **({"given_rate": rate, "rate_reason": "made up"} if rate else {}),
            },
        )
        for number, (account, debit, credit) in enumerate(rows):
            make(
                ctx,
                held,
                f"{key}:{name}:{number}",
                f"{name}:{number}",
                "opening_line",
                given={
                    "set_id": held.ids[name],
                    "account_id": account,
                    "debit": debit,
                    "credit": credit,
                },
            )


def book_opening(ctx: ListContext, held: Held, key: str, name: str) -> None:
    act(ctx, held, f"{key}:{name}:book", name, "opening_set", "book")


class Company:
    """Its accounts, its documents by name, and what is done with them."""

    def __init__(self, cast: Cast) -> None:
        self.cast = cast
        self.admin = every_right(cast)
        self.held = Held()
        self.key = f"case:{self.held.run}"
        self.documents: dict[str, tuple[str, UUID, Entry]] = {}
        self.presses = 0
        with cast.staff(self.admin, frozenset()) as ctx:
            open_books(ctx, self.held, self.key)
            for name, group in (
                ("travel", "cost"),
                ("owed", "owed"),
                ("bank", "asset"),
                ("retained", "owed"),
                ("starting", "owed"),
                ("exchange", "cost"),
            ):
                open_account(ctx, self.held, name, group)
            for name, use in (
                ("retained", "retained"),
                ("starting", "opening"),
                ("exchange", "exchange"),
            ):
                act(
                    ctx,
                    self.held,
                    f"{self.key}:{use}",
                    f"own:{name}",
                    "account",
                    "use_for",
                    values={"use": use, "value": "", "why": ""},
                )

    def account(self, name: str) -> UUID:
        return UUID(self.held.ids[f"own:{name}"])

    # -- documents ----------------------------------------------------------------

    def _say(self, name: str, kind: str, entry: Entry, *, off: bool) -> None:
        document = uuid4()
        self.documents[name] = (kind, document, entry)
        with self.cast.staff(self.admin, frozenset()) as ctx, self._books(off):
            booking.bound_ledger().book(
                ctx.db,
                tenant_id=ctx.tenant_id,
                owner=OWNER,
                kind=kind,
                document_id=document,
                entry=entry,
                actor_id=ctx.actor_id,
            )

    @contextmanager
    def _books(self, off: bool) -> Iterator[None]:
        with posting():
            if not off:
                yield
                return
            with planted(booking, "_ledger", booking.OrderKeeper()):
                yield

    def book_at_once(self, name: str) -> None:
        """What was kept, told again with Accounting on, before anybody pressed."""
        kind, document, entry = self.documents[name]
        with self.cast.staff(self.admin, frozenset()) as ctx, self._books(False):
            booking.bound_ledger().book(
                ctx.db,
                tenant_id=ctx.tenant_id,
                owner=OWNER,
                kind=kind,
                document_id=document,
                entry=entry,
                actor_id=ctx.actor_id,
            )

    def made_from_kept(self, name: str) -> bool:
        """Whether the books take the kept order for that of its entry."""
        kind, document, _ = self.documents[name]
        with self.cast.staff(self.admin, frozenset()) as ctx:
            found = _kept_as(ctx.db, ctx.tenant_id, (OWNER, kind, document))
        return found is not None

    def claim(
        self,
        name: str,
        day: date,
        *,
        off: bool = True,
        currency: str = "NGN",
        rate: str | None = None,
    ) -> None:
        lines = (
            Line(self.account("travel"), debit=AMOUNT),
            Line(self.account("owed"), credit=AMOUNT),
        )
        said = None if rate is None else Decimal(rate)
        self._say(name, CLAIM, Entry(day, currency, lines, said), off=off)

    def pay(
        self,
        name: str,
        claim: str,
        day: date,
        *,
        off: bool = True,
        currency: str = "NGN",
        rate: str | None = None,
        amount: Decimal = AMOUNT,
    ) -> None:
        kind, document, _ = self.documents[claim]
        lines = (
            Line(self.account("owed"), debit=amount, settles=(OWNER, kind, document)),
            Line(self.account("bank"), credit=amount),
        )
        said = None if rate is None else Decimal(rate)
        self._say(name, PAYMENT, Entry(day, currency, lines, said), off=off)

    def take_back(self, name: str, day: date, *, off: bool = True) -> None:
        kind, document, _ = self.documents[name]
        with self.cast.staff(self.admin, frozenset()) as ctx, self._books(off):
            booking.bound_ledger().reverse(
                ctx.db,
                tenant_id=ctx.tenant_id,
                owner=OWNER,
                kind=kind,
                document_id=document,
                day=day,
                reason="made up",
                actor_id=ctx.actor_id,
            )

    def refused(
        self, name: str, day: date, kind: str = CLAIM, total: int | None = None
    ) -> None:
        """A claim with Accounting on that the ledger refused; it waits there. So
        does a daily total of another application, by its ``total`` number."""
        self._remember(name, day, kind)
        kind, document, entry = self.documents[name]
        with self.cast.staff(self.admin, frozenset()) as ctx, self._books(False):
            own_ledger().not_booked(
                ctx.db,
                tenant_id=ctx.tenant_id,
                owner=OWNER,
                kind=kind,
                document_id=document,
                entry=entry,
                reason="No account is set for travel.",
                actor_id=ctx.actor_id,
                total=total,
            )

    def _remember(self, name: str, day: date, kind: str) -> None:
        lines = (
            Line(self.account("travel"), debit=AMOUNT),
            Line(self.account("owed"), credit=AMOUNT),
        )
        self.documents[name] = (kind, uuid4(), Entry(day, "NGN", lines))

    # -- the books ------------------------------------------------------------------

    def draft(
        self,
        day: date,
        name: str = "all",
        *,
        currency: str = "NGN",
        rate: str = "",
        **amounts: int,
    ) -> None:
        """The balances of ``day``, in thousands: above nought a debit."""
        rows = tuple(
            (
                self.held.ids[f"own:{account}"],
                f"{said * 1000}.00" if said > 0 else "",
                f"{-said * 1000}.00" if said < 0 else "",
            )
            for account, said in amounts.items()
        )
        draft_opening(
            self.cast,
            self.held,
            self.key,
            name,
            day,
            rows,
            currency=currency,
            rate=rate,
        )

    def opening(
        self,
        day: date,
        name: str = "all",
        *,
        currency: str = "NGN",
        rate: str = "",
        **amounts: int,
    ) -> None:
        """Drafted, and booked in a save of its own, as a person presses it."""
        self.draft(day, name, currency=currency, rate=rate, **amounts)
        with self.cast.staff(self.admin, frozenset()) as ctx:
            book_opening(ctx, self.held, self.key, name)

    def opening_taken_back(self, day: date, name: str = "all") -> None:
        with self.cast.staff(self.admin, frozenset()) as ctx:
            carry_out(
                ctx,
                OpeningSet,
                "reverse",
                UUID(self.held.ids[name]),
                key=f"{self.key}:{name}:reverse:{day.isoformat()}",
                reason="made up",
                day=day,
            )

    def press(self, key: str = "") -> None:
        """ "Book what was kept" on this month."""
        self.presses += 1
        with self.cast.staff("controller", PRESSER) as ctx:
            self.pressed(ctx, key or f"{self.key}:press:{self.presses}")

    def pressed(self, ctx: ListContext, key: str) -> None:
        today = datetime.now(UTC).date()
        month = ctx.db.scalars(
            select(FiscalPeriod.id).where(
                FiscalPeriod.tenant_id == ctx.tenant_id,
                FiscalPeriod.start_date <= today,
                FiscalPeriod.end_date >= today,
            )
        ).one()
        carry_out(ctx, FiscalPeriod, "book_kept", month, key=key)

    def month(self, action: str) -> None:
        """Last month closed, or opened again, by its button."""
        self.presses += 1
        first = last_month(1)
        with self.cast.app_key(), self.cast.staff("controller", PRESSER) as ctx:
            month = ctx.db.scalars(
                select(FiscalPeriod.id).where(
                    FiscalPeriod.tenant_id == ctx.tenant_id,
                    FiscalPeriod.start_date == first,
                )
            ).one()
            key = f"{self.key}:{action}:{self.presses}"
            why = "Entered late" if action == "reopen" else ""
            carry_out(ctx, FiscalPeriod, action, month, key=key, reason=why)

    def stands(self) -> tuple[int, int, int, int]:
        """(travel, owed, bank, retained) in thousands; the opening account is at
        nought, or the year couldn't be closed."""
        with self.cast.staff(self.admin, frozenset()) as ctx:
            found = [
                balance(ctx, self.held.ids[f"own:{name}"]) / 1000
                for name in ("travel", "owed", "bank", "retained")
            ]
            assert balance(ctx, self.held.ids["own:starting"]) == 0
        assert all(one == int(one) for one in found), found
        travel, owed, bank, retained = (int(one) for one in found)
        return travel, owed, bank, retained

    def entries(self) -> list[tuple[str, int]]:
        """`dated`, with the day of the month only."""
        found = [(name, day.day) for name, day in self.dated()]
        return sorted(found, key=lambda one: (one[1], one[0]))

    def dated(self) -> list[tuple[str, date]]:
        """Every entry of the documents by name and posting day: ``P``, ``P back``
        for its reversal, ``P against the opening`` for its opposite there, and ``P
        currency difference`` for what a foreign one leaves."""
        names = {str(i): (n, k) for n, (k, i, _) in self.documents.items()}
        with self.cast.staff(self.admin, frozenset()) as ctx:
            rows = ctx.db.scalars(
                select(JournalEntry).where(JournalEntry.tenant_id == ctx.tenant_id)
            ).all()
            by_id = {row.id: row for row in rows}
            found = []
            for row in rows:
                of = row
                if row.reverses_journal_id is not None:
                    of = by_id[row.reverses_journal_id]
                if of.source_owner != OWNER:
                    continue
                name, kind = names[of.source_document_id]
                if of.source_document_kind != kind:
                    assert of.source_document_kind == f"{kind}_opening_back"
                    name = f"{name} against the opening"
                if of.source_version.startswith("settles:"):
                    name = f"{name} currency difference"
                if row is not of:
                    name = f"{name} back"
                found.append((name, row.posting_date))
        return sorted(found, key=lambda one: (one[1], one[0]))

    def waiting(self) -> int:
        """What is still kept, in or out of a list to others."""
        with self.cast.staff(self.admin, frozenset()) as ctx:
            return len(booking.kept_not_sent(ctx.db, ctx.tenant_id)) + len(
                booking.ended_before_sent(ctx.db, ctx.tenant_id)
            )


__all__ = [
    "AMOUNT",
    "CLAIM",
    "Company",
    "OWNER",
    "PAYMENT",
    "PRESSER",
    "book_opening",
    "draft_opening",
    "last_month",
    "posting",
]
