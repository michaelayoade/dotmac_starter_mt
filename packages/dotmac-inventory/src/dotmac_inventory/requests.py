"""Material requests and the movements that answer them.

Nothing here moves stock: it prepares draft movements, which the store books.
What was issued and returned is read from the booked movements. A line of an
issue names the request line it answers (``cause_line``); a line of a return
names the issue line it gives back.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.commands import Answer, Key, Locked
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError, DomainError
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.record_actions import (
    Act,
    Step,
    actions_of,
    after_action,
    carried_by,
    carry_out,
)
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_inventory.actions import (
    booked,
    confirmed_as,
)
from dotmac_inventory.contracts import (
    RETURN_CAUSES,
    RETURNED_ISSUE,
    DocumentKind,
    DocumentStatus,
)
from dotmac_inventory.free import free_stock
from dotmac_inventory.manifest import module
from dotmac_inventory.models import (
    Item,
    MaterialRequest,
    MaterialRequestLine,
    RequestStatus,
    StockDocument,
    StockDocumentLine,
)
from dotmac_inventory.settings import ISSUE_AFTER_HOURS
from dotmac_inventory.transit import TRANSIT, answered

ASKED = "material_request"
RETURNED = RETURNED_ISSUE
#: A request is answered by an issue, or by a transfer to where it is used.
_GIVES = (DocumentKind.ISSUE, DocumentKind.TRANSFER)


def _lines(db: Session, tenant_id: UUID, request_id: UUID) -> list[MaterialRequestLine]:
    return list(
        db.scalars(
            select(MaterialRequestLine)
            .where(
                MaterialRequestLine.tenant_id == tenant_id,
                MaterialRequestLine.request == request_id,
            )
            .order_by(MaterialRequestLine.line)
        )
    )


def moved(
    db: Session,
    tenant_id: UUID,
    movements: tuple[DocumentKind, ...],
    caused: str,
    line_ids: Iterable[UUID],
) -> dict[str, Decimal]:
    """By the line answered: the booked quantity."""
    found = db.execute(
        select(StockDocumentLine.cause_line, func.sum(StockDocumentLine.quantity))
        .join(StockDocument, StockDocument.id == StockDocumentLine.document)
        .where(
            StockDocumentLine.tenant_id == tenant_id,
            StockDocumentLine.cause_line.in_([str(x) for x in line_ids]),
            StockDocument.tenant_id == tenant_id,
            StockDocument.movement.in_(movements),
            StockDocument.caused_by_kind == caused,
            StockDocument.status == DocumentStatus.BOOKED,
        )
        .group_by(StockDocumentLine.cause_line)
    ).all()
    return {str(line): Decimal(quantity) for line, quantity in found}


def outstanding(
    db: Session, tenant_id: UUID, request_id: UUID
) -> list[tuple[MaterialRequestLine, Decimal]]:
    lines = _lines(db, tenant_id, request_id)
    done = moved(db, tenant_id, _GIVES, ASKED, [x.id for x in lines])
    return [
        (line, line.quantity - done.get(str(line.id), Decimal(0)))
        for line in lines
        if line.quantity > done.get(str(line.id), Decimal(0))
    ]


def available(db: Session, tenant_id: UUID, item: UUID, warehouse: UUID) -> Decimal:
    return max(free_stock(db, tenant_id, item, warehouse), Decimal(0))


def _draft(
    ctx: ListContext,
    movement: DocumentKind,
    caused: str,
    lines: list[dict[str, Any]],
    project_id: UUID | None = None,
    **warehouses: UUID,
) -> UUID:
    document = StockDocument(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        status=DocumentStatus.DRAFT,
        movement=movement,
        happened_on=company_day(ctx.db, ctx.tenant_id, ctx.now),
        caused_by_kind=caused,
        project_id=project_id,
        **warehouses,
    )
    ctx.db.add(document)
    ctx.db.flush()
    for number, line in enumerate(lines, start=1):
        ctx.db.add(
            StockDocumentLine(
                tenant_id=ctx.tenant_id, document=document.id, line=number, **line
            )
        )
    ctx.db.flush()
    return document.id


def cancelled_lines(db: Session, tenant_id: UUID, line_ids: Iterable[UUID]) -> set[str]:
    """The request lines whose prepared draft the store cancelled: the program
    prepares no other one."""
    return {
        cause
        for cause in db.scalars(
            select(StockDocumentLine.cause_line)
            .join(StockDocument, StockDocument.id == StockDocumentLine.document)
            .where(
                StockDocumentLine.tenant_id == tenant_id,
                StockDocumentLine.cause_line.in_([str(x) for x in line_ids]),
                StockDocument.caused_by_kind == ASKED,
                StockDocument.status == DocumentStatus.CANCELLED,
            )
        )
        if cause is not None
    }


def _has_draft(db: Session, tenant_id: UUID, line_ids: Iterable[UUID]) -> bool:
    return (
        db.scalar(
            select(StockDocumentLine.id)
            .join(StockDocument, StockDocument.id == StockDocumentLine.document)
            .where(
                StockDocumentLine.tenant_id == tenant_id,
                StockDocumentLine.cause_line.in_([str(x) for x in line_ids]),
                StockDocument.caused_by_kind == ASKED,
                StockDocument.status == DocumentStatus.DRAFT,
            )
            .limit(1)
        )
        is not None
    )


def prepare_issue(
    ctx: ListContext, request: MaterialRequest, *, pass_held: bool = False
) -> UUID | None:
    """A draft issue of what is outstanding and in the store, unless one waits
    for the store already. The request is locked and read again first, so two at
    once prepare one; ``pass_held`` leaves one somebody else holds."""
    held = ctx.db.scalar(
        select(MaterialRequest)
        .where(
            MaterialRequest.tenant_id == ctx.tenant_id,
            MaterialRequest.id == request.id,
        )
        .with_for_update(skip_locked=pass_held)
        .execution_options(populate_existing=True)
    )
    if held is None or held.status != RequestStatus.APPROVED:
        return None
    wanted = outstanding(ctx.db, ctx.tenant_id, request.id)
    stopped = cancelled_lines(ctx.db, ctx.tenant_id, [x.id for x, _ in wanted])
    wanted = [x for x in wanted if str(x[0].id) not in stopped]
    if not wanted or _has_draft(ctx.db, ctx.tenant_id, [x.id for x, _ in wanted]):
        return None
    left: dict[UUID, Decimal] = {}
    lines: list[dict[str, Any]] = []
    for line, quantity in wanted:
        free = left.setdefault(
            line.item,
            available(ctx.db, ctx.tenant_id, line.item, request.warehouse),
        )
        taken = min(free, quantity)
        if taken <= 0:
            continue
        left[line.item] = free - taken
        lines.append({"item": line.item, "quantity": taken, "cause_line": str(line.id)})
    if not lines:
        return None
    if request.to_warehouse is not None:
        return _draft(
            ctx,
            DocumentKind.TRANSFER,
            ASKED,
            lines,
            project_id=request.project_id,
            from_warehouse=request.warehouse,
            to_warehouse=request.to_warehouse,
        )
    return _draft(
        ctx,
        DocumentKind.ISSUE,
        ASKED,
        lines,
        project_id=request.project_id,
        from_warehouse=request.warehouse,
    )


def return_to_store(
    ctx: ListContext, document_id: UUID, values: Mapping[str, Any]
) -> None:
    """A draft receipt of what this issue took out and has not come back; the
    store sets the quantities that came and books it."""
    issue = ctx.db.get(StockDocument, document_id)
    if (
        issue is None
        or issue.tenant_id != ctx.tenant_id
        or issue.movement != DocumentKind.ISSUE
        or issue.status != DocumentStatus.BOOKED
    ):
        raise ConflictError("Only a booked issue can be returned.", code="blocked")
    lines = list(
        ctx.db.scalars(
            select(StockDocumentLine)
            .where(
                StockDocumentLine.tenant_id == ctx.tenant_id,
                StockDocumentLine.document == issue.id,
            )
            .order_by(StockDocumentLine.line)
        )
    )
    back = moved(
        ctx.db, ctx.tenant_id, (DocumentKind.RECEIPT,), RETURNED, [x.id for x in lines]
    )
    wanted: list[dict[str, Any]] = []
    for line in lines:
        quantity = line.quantity - back.get(str(line.id), Decimal(0))
        if quantity <= 0:
            continue
        item = ctx.db.get(Item, line.item)
        assert item is not None
        wanted.append(
            {
                "item": line.item,
                "quantity": quantity,
                "cause_line": str(line.id),
                "unit_cost": abs(Decimal(line.value or 0)) / line.quantity,
                "currency_code": item.currency_code,
                "lot": line.lot,
                "serial": line.serial,
            }
        )
    if not wanted:
        raise ConflictError("All of it has come back.", code="blocked")
    assert issue.from_warehouse is not None
    _draft(
        ctx,
        DocumentKind.RECEIPT,
        RETURNED,
        wanted,
        to_warehouse=issue.from_warehouse,
    )


def _issues_of(db: Session, tenant_id: UUID, line_ids: list[UUID]) -> list[UUID]:
    """The booked issues that answered these request lines."""
    return list(
        db.scalars(
            select(StockDocument.id)
            .join(StockDocumentLine, StockDocumentLine.document == StockDocument.id)
            .where(
                StockDocument.tenant_id == tenant_id,
                StockDocument.movement == DocumentKind.ISSUE,
                StockDocument.status == DocumentStatus.BOOKED,
                StockDocument.caused_by_kind == ASKED,
                StockDocumentLine.cause_line.in_([str(x) for x in line_ids]),
            )
            .distinct()
        )
    )


def give_back(ctx: ListContext, request_id: UUID, values: Mapping[str, Any]) -> None:
    """A part given back: a draft return for each issue of this request that
    has not all come back. The store sets what came and books it."""
    made = False
    for issue_id in _issues_of(
        ctx.db, ctx.tenant_id, [x.id for x in _lines(ctx.db, ctx.tenant_id, request_id)]
    ):
        try:
            return_to_store(ctx, issue_id, values)
            made = True
        except ConflictError:  # all of that issue has come back
            continue
    if not made:
        raise ConflictError("Nothing issued is left to return.", code="blocked")


def _over(ctx: ListContext, document: StockDocument) -> str | None:
    """Why booking would issue more than asked, or take back more than issued.
    The answered lines are locked, so two bookings are judged one by one."""
    if document.caused_by_kind not in (ASKED, RETURNED, TRANSIT):
        return None
    taking: dict[str, Decimal] = {}
    for line in ctx.db.scalars(
        select(StockDocumentLine).where(
            StockDocumentLine.tenant_id == ctx.tenant_id,
            StockDocumentLine.document == document.id,
        )
    ):
        if not line.cause_line:
            return "Every line names the line it answers."
        quantity = line.quantity
        if document.movement == DocumentKind.CORRECTION:
            if quantity >= 0:
                return "What was lost on the way only goes out."
            quantity = -quantity
        taking[line.cause_line] = taking.get(line.cause_line, 0) + quantity
    ids = [UUID(x) for x in taking]
    asked: Any = (
        MaterialRequestLine if document.caused_by_kind == ASKED else StockDocumentLine
    )
    most = {
        str(row.id): row.quantity
        for row in ctx.db.scalars(
            select(asked)
            .where(asked.tenant_id == ctx.tenant_id, asked.id.in_(ids))
            .with_for_update()
        )
    }
    if document.caused_by_kind == TRANSIT and ctx.db.scalar(
        select(StockDocumentLine.id)
        .join(StockDocument, StockDocument.id == StockDocumentLine.document)
        .where(
            StockDocumentLine.tenant_id == ctx.tenant_id,
            StockDocumentLine.id.in_(ids),
            StockDocument.status != DocumentStatus.BOOKED,
        )
        .limit(1)
    ):
        return "The transfer it answers is no longer booked."
    if document.caused_by_kind == ASKED:
        done = moved(ctx.db, ctx.tenant_id, _GIVES, ASKED, ids)
        requests = ctx.db.scalars(
            select(MaterialRequest.status)
            .join(
                MaterialRequestLine,
                MaterialRequestLine.request == MaterialRequest.id,
            )
            .where(
                MaterialRequest.tenant_id == ctx.tenant_id,
                MaterialRequestLine.id.in_(ids),
            )
        ).all()
        if any(status != RequestStatus.APPROVED for status in requests):
            return "The request is not approved."
    elif document.caused_by_kind == TRANSIT:
        done = answered(ctx.db, ctx.tenant_id, ids)
    else:
        done = moved(ctx.db, ctx.tenant_id, (DocumentKind.RECEIPT,), RETURNED, ids)
    if any(
        key not in most or done.get(key, 0) + quantity > most[key]
        for key, quantity in taking.items()
    ):
        return "More than was asked or issued."
    return None


def book_movement(
    ctx: ListContext,
    document_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    act = Act(document_id, reason=reason, day=day, values=dict(values or {}))
    with conflict_savepoint(ctx.db):
        document = ctx.db.get(StockDocument, document_id)
        if document is not None and document.tenant_id == ctx.tenant_id:
            if document.status == DocumentStatus.DRAFT and (
                why := _over(ctx, document)
            ):
                raise ConflictError(why, code="blocked")
        return booked(ctx, act, key)


carried_by(StockDocument, "book", book_movement)


def _request_also(
    db: Session, tenant_id: UUID, record_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    return {MaterialRequestLine: [x.id for x in _lines(db, tenant_id, record_id)]}


def _has_lines(locked: Locked, row: Any) -> str | None:
    if row.to_warehouse == row.warehouse:
        return "Deliver to another store, or leave it empty."
    if row.visit_id is not None and row.to_warehouse is None:
        # what a visit uses is booked when the visit is approved; an issue
        # here as well would take it, and cost it, twice
        return "For a visit, say which store it is delivered to."
    return None if locked.all(MaterialRequestLine) else "Add a line."


def _not_theirs(locked: Locked, row: Any) -> str | None:
    if row.asked_by_ref == locked.actor_id:
        return None
    return "Only who asked takes this back."


def cost_totals(ctx: ListContext, project_id: UUID) -> list[tuple[str, Decimal]]:
    """What was handed out for a project, less what came back. A transfer is no
    cost; reversed movements are not counted."""
    out: dict[str, Decimal] = {}
    for movement, caused, unit, value in ctx.db.execute(
        select(
            StockDocument.movement,
            StockDocument.caused_by_kind,
            func.coalesce(StockDocumentLine.currency_code, Item.currency_code),
            StockDocumentLine.value,
        )
        .join(StockDocumentLine, StockDocumentLine.document == StockDocument.id)
        .join(Item, Item.id == StockDocumentLine.item)
        .where(
            StockDocument.tenant_id == ctx.tenant_id,
            StockDocumentLine.tenant_id == ctx.tenant_id,
            StockDocument.project_id == project_id,
            StockDocument.status == DocumentStatus.BOOKED,
        )
    ):
        if movement == DocumentKind.ISSUE:
            sign = 1
        elif movement == DocumentKind.RECEIPT and caused in RETURN_CAUSES:
            sign = -1
        else:
            continue
        out[unit] = out.get(unit, Decimal(0)) + sign * abs(Decimal(value or 0))
    return sorted(out.items())


REQUEST_ACTIONS = actions_of(
    MaterialRequest,
    module=module,
    steps={
        "submit": Step(also=_request_also, blocked=_has_lines),
        "take_back": Step(blocked=_not_theirs),
    },
)


def _requests_of(db: Session, tenant_id: UUID, document_id: UUID) -> list[Any]:
    ids = [
        UUID(value)
        for value in db.scalars(
            select(StockDocumentLine.cause_line).where(
                StockDocumentLine.tenant_id == tenant_id,
                StockDocumentLine.document == document_id,
            )
        )
        if value
    ]
    return list(
        db.scalars(
            select(MaterialRequest)
            .join(
                MaterialRequestLine,
                MaterialRequestLine.request == MaterialRequest.id,
            )
            .where(
                MaterialRequest.tenant_id == tenant_id,
                MaterialRequestLine.id.in_(ids),
            )
            .distinct()
        )
    )


def keep_with_movements(ctx: ListContext, request: Any, key: Key) -> bool:
    """Marks a request issued, or opens it again, to match its movements. One
    save each: where something compulsory is missing only this request stays as
    it is; ``requests_job`` tries the marking again."""
    left = outstanding(ctx.db, ctx.tenant_id, request.id)
    step = None
    if request.status == RequestStatus.APPROVED and not left:
        step = "fulfil"
    elif request.status == RequestStatus.ISSUED and left:
        step = "reopen"
    if step is None:
        return False
    try:
        with conflict_savepoint(ctx.db):
            carry_out(
                ctx,
                MaterialRequest,
                step,
                request.id,
                key=Key(key.kind, f"{key.value}:{step}:{request.id}"),
            )
    except ConflictError as refused:
        if refused.code != "incomplete":
            raise
        return False
    return True


#: Told of a confirmed draft the books refused, by whoever composes notices.
Refused = Callable[[Session, UUID, Any], None]
#: Told of a request whose issue the store cancelled and whose stock has come
#: since: the request and the movement that brought it.
Arrived = Callable[[Session, UUID, Any, UUID], None]


def _arrived_since(db: Session, tenant_id: UUID, request: Any) -> UUID | None:
    """The latest booked movement that brought a cancelled line's item into the
    request's store after the store cancelled, if any."""
    left = outstanding(db, tenant_id, request.id)
    stopped = cancelled_lines(db, tenant_id, [x.id for x, _ in left])
    items = [line.item for line, _ in left if str(line.id) in stopped]
    if not items:
        return None
    since = db.scalar(
        select(func.max(StockDocument.updated_at))
        .join(StockDocumentLine, StockDocumentLine.document == StockDocument.id)
        .where(
            StockDocument.tenant_id == tenant_id,
            StockDocument.caused_by_kind == ASKED,
            StockDocument.status == DocumentStatus.CANCELLED,
            StockDocumentLine.cause_line.in_(list(stopped)),
        )
    )
    return db.scalar(
        select(StockDocument.id)
        .join(StockDocumentLine, StockDocumentLine.document == StockDocument.id)
        .where(
            StockDocument.tenant_id == tenant_id,
            StockDocument.status == DocumentStatus.BOOKED,
            StockDocument.to_warehouse == request.warehouse,
            StockDocument.updated_at >= since,
            StockDocumentLine.item.in_(items),
        )
        .order_by(StockDocument.updated_at.desc(), StockDocument.id)
        .limit(1)
    )


def _issue_waited(ctx: ListContext, key: Key, tell: Refused | None = None) -> int:
    """Books the draft issue of an approved request the set hours after its last
    change, where a person confirmed it as it stands; off at 0. It is booked on
    the day of the booking. One dated ahead waits for its day. One a person
    dated back, one asking for more than is outstanding and one the books refuse
    stay for the store; a refusal is kept on the draft and told."""
    hours = int(resolve(ctx.db, ISSUE_AFTER_HOURS, tenant_id=ctx.tenant_id))
    if hours <= 0:
        return 0
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    done = 0
    for request in ctx.db.scalars(
        select(MaterialRequest)
        .where(
            MaterialRequest.tenant_id == ctx.tenant_id,
            MaterialRequest.status == RequestStatus.APPROVED,
        )
        .order_by(MaterialRequest.created_at, MaterialRequest.id)
    ).all():
        open_ = {
            str(line.id): left
            for line, left in outstanding(ctx.db, ctx.tenant_id, request.id)
        }
        if not open_:
            continue
        drafts = ctx.db.scalars(
            select(StockDocument)
            .join(StockDocumentLine, StockDocumentLine.document == StockDocument.id)
            .where(
                StockDocument.tenant_id == ctx.tenant_id,
                StockDocument.caused_by_kind == ASKED,
                StockDocument.movement.in_(_GIVES),
                StockDocument.status == DocumentStatus.DRAFT,
                StockDocument.approved_by_ref.is_not(None),
                StockDocument.updated_at <= ctx.now - timedelta(hours=hours),
                StockDocumentLine.cause_line.in_(list(open_)),
            )
            .distinct()
        ).all()
        for draft in drafts:
            lines = ctx.db.scalars(
                select(StockDocumentLine).where(
                    StockDocumentLine.tenant_id == ctx.tenant_id,
                    StockDocumentLine.document == draft.id,
                )
            ).all()
            # changed since it was confirmed: a person looks again
            if draft.approved_digest != confirmed_as(draft, lines):
                continue
            if draft.happened_on < company_day(ctx.db, ctx.tenant_id, draft.created_at):
                continue
            if draft.happened_on > today:
                continue
            asked: dict[str, Decimal] = {}
            for line in lines:
                cause = line.cause_line or ""
                asked[cause] = asked.get(cause, Decimal(0)) + line.quantity
            if any(n > open_.get(c, Decimal(0)) for c, n in asked.items()):
                continue
            try:
                with conflict_savepoint(ctx.db):
                    draft.happened_on = today
                    ctx.db.flush()
                    carry_out(
                        ctx,
                        StockDocument,
                        "book",
                        draft.id,
                        key=Key(key.kind, f"{key.value}:book:{draft.id}"),
                    )
            except DomainError as refused:
                draft.refused_why = str(refused)[:500]
                ctx.db.flush()
                if tell is not None:
                    tell(ctx.db, ctx.tenant_id, draft)
                continue
            done += 1
            open_ = {c: n - asked.get(c, Decimal(0)) for c, n in open_.items()}
    return done


def requests_job(
    db: Session,
    scope: Any,
    run_context: Any,
    tell: Refused | None = None,
    arrived: Arrived | None = None,
) -> Any:
    """What a press left behind: approved requests whose movements have given
    everything, and the issue of what has come into the store by a road that
    tells nobody (a delivery accepted on its own record). Opening one again
    takes back, and is left to the press."""
    now = datetime.now(UTC)
    # the organisation's own run: the job's declared right, and nothing of a person
    ctx = ListContext(
        db, scope.tenant_id, None, running_job() or "", now, audience=STAFF
    )
    issued = _issue_waited(ctx, Key("job", f"{now:%Y%m%d%H%M%S}"), tell)
    kept = sum(
        keep_with_movements(ctx, request, Key("job", f"{now:%Y%m%d%H%M%S}"))
        for request in db.scalars(
            select(MaterialRequest)
            .where(
                MaterialRequest.tenant_id == scope.tenant_id,
                MaterialRequest.status == RequestStatus.APPROVED,
            )
            .order_by(MaterialRequest.created_at, MaterialRequest.id)
        )
    )
    prepared = refused = 0
    for request in db.scalars(
        select(MaterialRequest)
        .where(
            MaterialRequest.tenant_id == scope.tenant_id,
            MaterialRequest.status == RequestStatus.APPROVED,
        )
        .order_by(MaterialRequest.needed_by, MaterialRequest.created_at)
    ).all():
        try:
            with conflict_savepoint(db):
                made = prepare_issue(ctx, request, pass_held=True)
                if arrived is not None:
                    movement = _arrived_since(db, scope.tenant_id, request)
                    if movement is not None:
                        arrived(db, scope.tenant_id, request, movement)
        except DomainError:
            refused += 1
            continue
        prepared += made is not None
    # The outcome class belongs to the runner, which a module never imports.
    runner = sys.modules[type(run_context).__module__]
    return runner.JobOutcome(
        detail="matched",
        counters={
            "requests": kept,
            "issues": issued,
            "prepared": prepared,
            "refused": refused,
        },
    )


def _follow(
    ctx: ListContext, model: type, code: str, record_id: UUID, key: Key
) -> None:
    """After an action: keep the request with its movements, and prepare the
    issue of what can now be given."""
    if model is MaterialRequest and code == "approve":
        request = ctx.db.get(MaterialRequest, record_id)
        if request is not None:
            prepare_issue(ctx, request)
        return
    if model is not StockDocument or code not in ("book", "reverse"):
        return
    document = ctx.db.get(StockDocument, record_id)
    if document is None:
        return
    if document.caused_by_kind == ASKED:
        for request in _requests_of(ctx.db, ctx.tenant_id, record_id):
            keep_with_movements(ctx, request, key)
    if code == "book" and document.to_warehouse is not None:
        # something arrived: whoever waits for it in that store
        for request in ctx.db.scalars(
            select(MaterialRequest)
            .where(
                MaterialRequest.tenant_id == ctx.tenant_id,
                MaterialRequest.warehouse == document.to_warehouse,
                MaterialRequest.status == RequestStatus.APPROVED,
            )
            .order_by(MaterialRequest.needed_by, MaterialRequest.created_at)
        ):
            prepare_issue(ctx, request)


after_action(_follow)


# ------------------------------------------------------------ columns answered


def issued_column(
    db: Session, scope: Any, ids: Iterable[UUID], viewer: Any
) -> dict[UUID, Decimal]:
    wanted = list(ids)
    done = moved(db, scope.tenant_id, _GIVES, ASKED, wanted)
    return {x: done.get(str(x), Decimal(0)) for x in wanted}


def returned_column(
    db: Session, scope: Any, ids: Iterable[UUID], viewer: Any
) -> dict[UUID, Decimal]:
    """Of what was issued on a request line, how much has come back."""
    wanted = [str(x) for x in ids]
    answered = db.execute(
        select(StockDocumentLine.id, StockDocumentLine.cause_line)
        .join(StockDocument, StockDocument.id == StockDocumentLine.document)
        .where(
            StockDocumentLine.tenant_id == scope.tenant_id,
            StockDocumentLine.cause_line.in_(wanted),
            StockDocument.movement == DocumentKind.ISSUE,
            StockDocument.caused_by_kind == ASKED,
        )
    ).all()
    back = moved(
        db,
        scope.tenant_id,
        (DocumentKind.RECEIPT,),
        RETURNED,
        [issue_line for issue_line, _ in answered],
    )
    out = {UUID(x): Decimal(0) for x in wanted}
    for issue_line, request_line in answered:
        out[UUID(request_line)] += back.get(str(issue_line), Decimal(0))
    return out


def _refusal(db: Session, tenant_id: UUID, lines: Sequence[UUID]) -> str:
    """What the books said of a prepared issue of these lines that still waits."""
    return (
        db.scalar(
            select(StockDocument.refused_why)
            .join(StockDocumentLine, StockDocumentLine.document == StockDocument.id)
            .where(
                StockDocument.tenant_id == tenant_id,
                StockDocument.status == DocumentStatus.DRAFT,
                StockDocument.refused_why.is_not(None),
                StockDocumentLine.cause_line.in_([str(x) for x in lines]),
            )
            .order_by(StockDocument.updated_at.desc())
            .limit(1)
        )
        or ""
    )


def waiting_column(
    db: Session, scope: Any, ids: Iterable[UUID], viewer: Any
) -> dict[UUID, str]:
    """An approved request the store cannot fill today, or whose prepared issue
    the books refused."""
    found: dict[UUID, str] = {}
    for request in db.scalars(
        select(MaterialRequest).where(
            MaterialRequest.tenant_id == scope.tenant_id,
            MaterialRequest.id.in_(list(ids)),
            MaterialRequest.status == RequestStatus.APPROVED,
        )
    ):
        left = outstanding(db, scope.tenant_id, request.id)
        wanted: dict[UUID, Decimal] = {}
        for line, quantity in left:
            wanted[line.item] = wanted.get(line.item, Decimal(0)) + quantity
        if why := _refusal(db, scope.tenant_id, [x.id for x, _ in left]):
            found[request.id] = f"Not booked: {why}"
        elif cancelled_lines(db, scope.tenant_id, [x.id for x, _ in left]):
            found[request.id] = "Cancelled by the store: issue by hand"
        elif any(
            quantity > available(db, scope.tenant_id, item, request.warehouse)
            for item, quantity in wanted.items()
        ):
            found[request.id] = "Waiting for stock"
    return found


__all__ = [
    "REQUEST_ACTIONS",
    "book_movement",
    "cost_totals",
    "give_back",
    "issued_column",
    "moved",
    "outstanding",
    "cancelled_lines",
    "prepare_issue",
    "return_to_store",
    "returned_column",
    "waiting_column",
]
