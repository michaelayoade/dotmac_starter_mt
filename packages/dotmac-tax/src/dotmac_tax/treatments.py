"""What one customer's tax treatment is, from a day to a day, with its proof.

This is the only place where it is said of a customer: `treated_codes` is what
whoever works out a sale asks, with the codes of the category, and gets the
codes to use instead. No treatment for the day, or none with the proof asked
for, is ordinary tax. A position that can't be applied is refused, never taken
as ordinary.
"""

from __future__ import annotations

import sys
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    Use,
    day,
    kind,
    link,
    none,
    reference,
    text,
    whole,
)
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.lists import ListContext
from dotmac_kernel.party_held import ignored, says
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import (
    CheckConstraint,
    ForeignKeyConstraint,
    event,
    func,
    inspect,
    select,
)
from sqlalchemy.orm import Mapped, Session, object_session

from dotmac_tax.contracts import TaxSubjectClassificationInput
from dotmac_tax.models import (
    FROM_TREATMENT,
    SCHEMA,
    TaxCode,
    TaxRule,
    TaxSubjectClassification,
)
from dotmac_tax.positions import FISCAL_POSITIONS, FiscalPosition, FiscalPositionMap
from dotmac_tax.service import (
    WITHHELD_FROM_US,
    Refused,
    _classification_fingerprint,
)
from dotmac_tax.settings import (
    EXEMPT_WITHOUT_TAX,
    TREATMENT_PROOF_REQUIRED,
    TREATMENT_TELL_CUSTOMER,
    TREATMENT_WARNING_DAYS,
)

#: Who is told that a treatment ends soon; nobody composed: nobody is told.
TREATMENT_ENDING_POINT: Final = "tax.treatment_ending"
_SHOWN = Use.LIST | Use.CREATE
_CHANGED = Use.LIST | Use.CREATE | Use.CHANGE


class CustomerTaxTreatment(Record):
    __tablename__ = "customer_tax_treatments"
    __kind__ = kind(
        "customer_tax_treatment",
        "Customer's tax treatment",
        no_own_fields="which fiscal position a customer holds, or which tax they "
        "keep back, and why",
        # its own list: a kind's read right names its dataset
        read="tax.customer_treatment.read",
        change="tax.customer_treatment.change",
        lifecycle=none("from a day to a day"),
        ends="ends_on",
        never_from_file="It changes what tax a customer pays.",
        sees=EVERYONE_WITH_THE_RIGHT,
        title="proof",
        files=True,
    )
    __table_args__ = (
        CheckConstraint(
            "ends_on >= starts_on", name="ck_customer_tax_treatments_dates"
        ),
        CheckConstraint(
            "(position_id IS NULL) <> (keeps_back_code_id IS NULL)",
            name="ck_customer_tax_treatments_one",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "keeps_back_code_id"],
            [f"{SCHEMA}.tax_codes.tenant_id", f"{SCHEMA}.tax_codes.id"],
            ondelete="RESTRICT",
            name="fk_customer_tax_treatments_keeps_back",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "position_id"],
            [f"{SCHEMA}.fiscal_positions.tenant_id", f"{SCHEMA}.fiscal_positions.id"],
            ondelete="RESTRICT",
            name="fk_customer_tax_treatments_position",
        ),
        {"schema": SCHEMA},
    )

    #: optional as every reference to another module is; the check asks for it
    customer_id: Mapped[UUID | None] = reference(
        "Customer",
        why="the customer, where the customer module is on",
        of="customers.customer",
        kept="customer_name",
        uses=_SHOWN | Use.FILTER,
    )
    customer_name: Mapped[str | None] = text("Customer name", 200, uses=Use.PAGE)
    #: one of the two: how their sales are taxed, or a tax they keep back from
    #: what they pay (they then settle that part with a certificate)
    position_id: Mapped[UUID | None] = link(
        "fiscal_position", "Fiscal position", uses=_SHOWN
    )
    keeps_back_code_id: Mapped[UUID | None] = link(
        "tax_code", "Keeps back (tax)", uses=_SHOWN
    )
    proof: Mapped[str] = text("Proof (what it is)", 200, uses=_CHANGED | Use.SEARCH)
    starts_on: Mapped[date] = day("From", uses=_CHANGED)
    ends_on: Mapped[date] = day("To", uses=_CHANGED | Use.FILTER | Use.SORT)
    #: none until the first file is added on the record's page
    proof_files: Mapped[int | None] = whole("Files", minimum=0, uses=Use.LIST)


def _treatments(tenant_id: UUID, customer_id: UUID) -> Any:
    return select(CustomerTaxTreatment).where(
        CustomerTaxTreatment.tenant_id == tenant_id,
        CustomerTaxTreatment.customer_id == customer_id,
    )


def _refuse(words: str) -> None:
    raise ConflictError(words, code="blocked")


def classified(db: Session, tenant_id: UUID, subject: str, since: date) -> bool:
    """A party classification of ``subject`` stands on or after ``since``."""
    said = TaxSubjectClassification
    return (
        db.scalar(
            select(said.id)
            .where(
                said.tenant_id == tenant_id,
                said.subject_kind == "party",
                said.subject_ref == subject,
                ~said.source_ref.startswith(FROM_TREATMENT),
                said.effective_to.is_(None) | (said.effective_to >= since),
            )
            .limit(1)
        )
        is not None
    )


def kept_back_by(
    db: Session, tenant_id: UUID, subject: str, on: date
) -> tuple[UUID, ...]:
    """The taxes a customer's own treatment says they keep back on ``on``. One
    that waits for its proof doesn't count."""
    try:
        customer_id = UUID(subject)
    except ValueError:
        return ()
    row = CustomerTaxTreatment
    found = _treatments(tenant_id, customer_id).where(
        row.starts_on <= on,
        row.ends_on >= on,
        row.keeps_back_code_id.is_not(None),
    )
    needed = bool(resolve(db, TREATMENT_PROOF_REQUIRED, tenant_id=tenant_id))
    return tuple(
        x.keeps_back_code_id for x in db.scalars(found) if x.proof_files or not needed
    )


def held_by(
    db: Session, tenant_id: UUID, subject: str, since: date, until: date | None = None
) -> bool:
    """``subject`` is a customer with a treatment on some day from ``since``
    to ``until`` (no ``until``: any later day)."""
    try:
        customer_id = UUID(subject)
    except ValueError:
        return False
    row = CustomerTaxTreatment
    found = _treatments(tenant_id, customer_id).where(
        row.ends_on >= since, row.position_id.is_not(None)
    )
    if until is not None:
        found = found.where(row.starts_on <= until)
    return db.scalars(found.limit(1)).first() is not None


def _check_kept_back(
    db: Session, tenant_id: UUID, code_id: UUID, starts_on: date
) -> None:
    """A tax can be said to be kept back only where it has a published rule
    for that."""
    rule = db.scalar(
        select(TaxRule.id)
        .join(
            TaxCode,
            (TaxCode.tenant_id == TaxRule.tenant_id)
            & (TaxCode.id == TaxRule.tax_code_id),
        )
        .where(
            TaxRule.tenant_id == tenant_id,
            TaxRule.tax_code_id == code_id,
            TaxRule.is_published.is_(True),
            TaxRule.transaction_side == WITHHELD_FROM_US,
            # a treatment names no category, so a rate for one only is never
            # expected from it
            TaxRule.party_category.is_(None),
            TaxRule.effective_to.is_(None) | (TaxRule.effective_to >= starts_on),
            TaxCode.status == "active",
        )
        .limit(1)
    )
    if rule is None:
        _refuse(
            "This tax has no published rule for what every customer keeps "
            "back: add one first, or classify the customer."
        )


def _check_treatment(db: Session, row: CustomerTaxTreatment) -> None:
    tenant_id = row.tenant_id
    customer_id, position_id = row.customer_id, row.position_id
    starts_on, ends_on = row.starts_on, row.ends_on
    kept_back = row.keeps_back_code_id
    if not (customer_id and starts_on and ends_on):
        _refuse("Say the customer, and from and to.")
    if (position_id is None) == (kept_back is None):
        _refuse("Say a fiscal position, or a tax they keep back: one of the two.")
    if ends_on < starts_on:
        _refuse("It can't end before it begins.")
    other = CustomerTaxTreatment
    overlapping = _treatments(tenant_id, customer_id).where(
        other.id != row.id,
        other.starts_on <= ends_on,
        other.ends_on >= starts_on,
        # one position at a time; and each kept-back tax said once
        other.position_id.is_not(None)
        if kept_back is None
        else other.keeps_back_code_id == kept_back,
    )
    if db.scalars(overlapping.limit(1)).first() is not None:
        _refuse("This customer already has a treatment for some of these days.")
    if kept_back is not None:
        _check_kept_back(db, tenant_id, kept_back, starts_on)
        return
    if classified(db, tenant_id, str(customer_id), starts_on):
        _refuse(
            "This customer is also classified for a tax. End that first: a "
            "customer's treatment is said in one place."
        )
    position = db.get(FiscalPosition, position_id)
    if position is None or position.tenant_id != tenant_id or not position.active:
        _refuse("This fiscal position is not in use: choose another.")
    exchange = FiscalPositionMap
    no_tax = db.scalar(
        select(exchange.id)
        .where(
            exchange.tenant_id == tenant_id,
            exchange.position_id == position_id,
            exchange.no_tax.is_(True),
        )
        .limit(1)
    )
    if no_tax is not None:
        _refuse(
            "A sale can't have no tax at all: in this position, take a tax code "
            "with a 0% rule instead."
        )


def _holders(db: Session, tenant_id: UUID, position_id: UUID) -> Any:
    """Treatments of this position that have not ended, on the company's day."""
    row = CustomerTaxTreatment
    today = company_day(db, tenant_id, datetime.now(UTC))
    return db.scalars(
        select(row)
        .where(
            row.tenant_id == tenant_id,
            row.position_id == position_id,
            row.ends_on >= today,
        )
        .order_by(row.customer_name, row.id)
    ).all()


def _not_held(db: Session, tenant_id: UUID, position_id: UUID) -> None:
    held = _holders(db, tenant_id, position_id)
    if held:
        names = ", ".join(r.customer_name or str(r.customer_id) for r in held[:5])
        more = f" and {len(held) - 5} more" if len(held) > 5 else ""
        _refuse(f"Customers hold this position: {names}{more}. End theirs first.")


def _classify(connection: Any, row: CustomerTaxTreatment) -> None:
    """The classification Billing's expected tax names, written from the
    treatment: a new version for each change, with the treatment's dates. It is
    read only while the treatment itself counts (``withheld_codes``)."""
    said = TaxSubjectClassification.__table__
    subject = str(row.customer_id)
    mine = (
        said.c.tenant_id == row.tenant_id,
        said.c.tax_code_id == row.keeps_back_code_id,
        said.c.subject_kind == "party",
        said.c.subject_ref == subject,
    )
    last = connection.execute(select(func.max(said.c.version)).where(*mine))
    version = (last.scalar() or 0) + 1
    command = TaxSubjectClassificationInput(
        tax_code_id=row.keeps_back_code_id,
        subject_kind="party",
        subject_ref=subject,
        category_code="customer_treatment",
        version=version,
        effective_from=row.starts_on,
        effective_to=row.ends_on,
        basis_code="customer_tax_treatment",
        evidence_ref=f"treatment:{row.id}",
        published_by_ref="customer_tax_treatment",
        source_ref=f"{FROM_TREATMENT}{row.id}",
        source_version=str(version),
    )
    values = {
        **asdict(command),
        "tenant_id": row.tenant_id,
        "source_fingerprint": _classification_fingerprint(
            command,
            subject_ref=subject,
            category_code=command.category_code,
            basis_code=command.basis_code,
            evidence_ref=command.evidence_ref,
            published_by_ref=command.published_by_ref,
            source_ref=command.source_ref,
            source_version=command.source_version,
        ),
    }
    connection.execute(said.insert().values(published_at=datetime.now(UTC), **values))


@event.listens_for(CustomerTaxTreatment, "after_insert")
def _kept_back_made(_mapper: Any, connection: Any, row: Any) -> None:
    if row.keeps_back_code_id is not None:
        _classify(connection, row)


@event.listens_for(CustomerTaxTreatment, "after_update")
def _kept_back_changed(_mapper: Any, connection: Any, row: Any) -> None:
    said = inspect(row).attrs
    if row.keeps_back_code_id is not None and any(
        said[name].history.has_changes()
        for name in ("customer_id", "keeps_back_code_id", "starts_on", "ends_on")
    ):
        _classify(connection, row)


# Every road saves through these: the form, the import and the "Switch off"
# action alike.
@event.listens_for(CustomerTaxTreatment, "before_insert")
def _treatment_made(_mapper: Any, _connection: Any, row: Any) -> None:
    db = object_session(row)
    if db is not None:
        _check_treatment(db, row)


@event.listens_for(CustomerTaxTreatment, "before_update")
def _treatment_changed(_mapper: Any, _connection: Any, row: Any) -> None:
    db = object_session(row)
    said = inspect(row).attrs
    if db is not None and any(
        said[name].history.has_changes()
        for name in (
            "customer_id",
            "position_id",
            "keeps_back_code_id",
            "starts_on",
            "ends_on",
        )
    ):
        _check_treatment(db, row)


@event.listens_for(FiscalPosition, "before_update")
def _position_saved(_mapper: Any, _connection: Any, position: Any) -> None:
    db = object_session(position)
    if db is not None and not position.active:
        if inspect(position).attrs.active.history.has_changes():
            _not_held(db, position.tenant_id, position.id)


@event.listens_for(FiscalPositionMap, "before_insert")
@event.listens_for(FiscalPositionMap, "before_update")
def _line_saved(_mapper: Any, _connection: Any, line: Any) -> None:
    db = object_session(line)
    if (
        db is not None
        and line.no_tax
        and _holders(db, line.tenant_id, line.position_id)
    ):
        _refuse(
            "Customers hold this position, and a sale can't have no tax at all: "
            "take a tax code with a 0% rule instead."
        )


def holders_of(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """How many treatments use each position now or later: read before a line
    of it is changed."""
    return {each: str(len(_holders(db, scope.tenant_id, each))) for each in ids}


def counts(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """Whether each treatment is applied, or waits for its proof."""
    row = CustomerTaxTreatment
    needed = bool(resolve(db, TREATMENT_PROOF_REQUIRED, tenant_id=scope.tenant_id))
    rows = db.execute(
        select(row.id, row.proof_files).where(
            row.tenant_id == scope.tenant_id, row.id.in_(ids)
        )
    )
    return {
        record_id: "Doesn't count: no proof on file"
        if needed and not files
        else "Counts"
        for record_id, files in rows
    }


def proof_file_told(
    ctx: ListContext, record_id: UUID, file_id: UUID, added: bool
) -> None:
    row = ctx.db.get(CustomerTaxTreatment, record_id, with_for_update=True)
    if row is not None:
        row.proof_files = max(0, (row.proof_files or 0) + (1 if added else -1))
        ctx.db.flush()


@dataclass(frozen=True, slots=True)
class Treated:
    """The codes to use, and what a determination keeps of why."""

    codes: tuple[UUID, ...]
    #: empty: ordinary tax
    evidence: str = ""
    #: with no tax left, a price with tax in it is taken without the usual tax
    without_usual_tax: bool = False


def treated_codes(
    db: Session,
    *,
    tenant_id: UUID,
    customer_id: UUID | None,
    codes: tuple[UUID, ...],
    on: date,
) -> Treated:
    if customer_id is None:
        return Treated(codes)
    row_of = CustomerTaxTreatment
    row = db.scalars(
        _treatments(tenant_id, customer_id).where(
            row_of.starts_on <= on,
            row_of.ends_on >= on,
            row_of.position_id.is_not(None),
        )
    ).first()
    if row is None or (
        not row.proof_files
        and resolve(db, TREATMENT_PROOF_REQUIRED, tenant_id=tenant_id)
    ):
        return Treated(codes)
    taken: set[UUID] = set()
    for code in codes:
        try:
            found = FISCAL_POSITIONS.target.tax_code(  # type: ignore[attr-defined]
                db, tenant_id, row.position_id, code
            )
        except ConflictError as exc:
            raise Refused("The customer's fiscal position is not in use.") from exc
        if found is None:
            raise Refused(
                "The customer's fiscal position gives no tax code: take a code "
                "with a 0% rule instead."
            )
        taken.add(found)
    return Treated(
        codes=tuple(sorted(taken, key=str)),
        evidence=f"treatment:{row.id}:position:{row.position_id}",
        without_usual_tax=bool(resolve(db, EXEMPT_WITHOUT_TAX, tenant_id=tenant_id)),
    )


def tell_ending(db: Session, tenant_id: UUID, *, today: date) -> int:
    """Tell of treatments that end within the warning days. The teller keeps one
    telling to a treatment and its end day."""
    try:
        tellers = active_contributions(TREATMENT_ENDING_POINT)
    except ContributionError:
        tellers = ()
    if not tellers:
        return 0
    days = int(resolve(db, TREATMENT_WARNING_DAYS, tenant_id=tenant_id))
    row_of = CustomerTaxTreatment
    rows = db.scalars(
        select(row_of).where(
            row_of.tenant_id == tenant_id,
            row_of.ends_on >= today,
            row_of.ends_on <= today + timedelta(days=days),
        )
    ).all()
    to_customer = bool(resolve(db, TREATMENT_TELL_CUSTOMER, tenant_id=tenant_id))
    needed = bool(resolve(db, TREATMENT_PROOF_REQUIRED, tenant_id=tenant_id))

    def applied(row: CustomerTaxTreatment) -> bool:
        return bool(row.proof_files) or not needed

    told = 0
    for row in rows:
        # one that never counted ends nothing; one followed by another that
        # counts from the next day ends nothing either
        next_one = db.scalars(
            _treatments(tenant_id, row.customer_id).where(
                row_of.starts_on == row.ends_on + timedelta(days=1)
            )
        ).first()
        if not applied(row) or (next_one is not None and applied(next_one)):
            continue
        told += 1
        for teller in tellers:
            teller.target.tell(  # type: ignore[attr-defined]
                db,
                tenant_id,
                customer_id=row.customer_id,
                treatment_id=row.id,
                ends_on=row.ends_on,
                tell_customer=to_customer,
            )
    return told


def tell_ending_job(session: Session, scope: Any, run_context: Any) -> Any:
    today = company_day(session, scope.tenant_id, datetime.now(UTC))
    told = tell_ending(session, scope.tenant_id, today=today)
    outcome = getattr(sys.modules[type(run_context).__module__], "JobOutcome")  # noqa: B009
    return outcome(detail=f"told of {told}", counters={"told": told})


TREATMENT_JOBS: Final[tuple[JobSpec, ...]] = (
    JobSpec(
        code="tax.tell_ending",
        handler="dotmac_tax.treatments:tell_ending_job",
        plane="tenant",
        interval_seconds=86400,
        description="Tell of customers' tax treatments that end soon.",
    ),
)

__all__ = [
    "TREATMENT_ENDING_POINT",
    "TREATMENT_JOBS",
    "CustomerTaxTreatment",
    "Treated",
    "classified",
    "counts",
    "held_by",
    "holders_of",
    "proof_file_told",
    "tell_ending",
    "treated_codes",
]


# what a merge and a retiring do with each column that may name a person
says(
    CustomerTaxTreatment.customer_id,
    ignored("a customer account, which a merge never changes"),
)
