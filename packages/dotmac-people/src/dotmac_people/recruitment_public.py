"""The applicant's own road: the page to apply on, and their link.

Both are off until the company switches them on. The page gives one answer
whatever happened to what was sent, so nobody learns whether somebody applied
before. The link is the kernel's: a code to the application's own address, and
it signs nobody in."""

from __future__ import annotations

import logging
import unicodedata
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID, uuid4

import jinja2
from dotmac_kernel import access_links
from dotmac_kernel.access_links import (
    HeldAddress,
    LinkAct,
    LinkDone,
    LinkError,
    LinkPurpose,
    LinkRefused,
)
from dotmac_kernel.audit_record import set_audit_actor
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.middleware.csrf import require_csrf
from dotmac_kernel.middleware.rate_limit import (
    AccountAttemptUnavailable,
    public_page_over_limit,
)
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.page_addresses import outside_address
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.record_kind import action
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import get_spec, resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_ui import template_dir
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.datastructures import FormData, UploadFile

from dotmac_people import recruitment, work
from dotmac_people.models import Employee
from dotmac_people.records import JobApplication, JobOffer, JobOpening
from dotmac_people.settings import (
    RECRUITING,
    RECRUITMENT_FILE_MB,
    RECRUITMENT_KEPT_DAYS,
    RECRUITMENT_LINK,
    RECRUITMENT_PER_ADDRESS,
    RECRUITMENT_PER_DAY,
    RECRUITMENT_PER_VISITOR,
    RECRUITMENT_PUBLIC,
)

logger = logging.getLogger(__name__)

_HERE = Path(__file__).resolve().parent
_HEADERS: Final = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "same-origin",
    "X-Robots-Tag": "noindex, nofollow",
}
_NOT_TODAY: Final = (
    "We can't take more applications today. Nothing was kept: please try again "
    "tomorrow."
)
_CLOSED: Final = "This page is not open."


_BY_LINK: Final = "applicant_link"
ANSWERED: Final = NoticeDeclaration(
    code="people.applicant_answered",
    label="An applicant answered",
    variables=("opening", "answer"),
    audiences=("person",),
    outside=(),
    sample={"opening": "Buyer", "answer": "accepted the offer"},
)
ANSWERED_TEXT: Final = MessageText(
    ANSWERED.code,
    "{opening}: an applicant answered",
    "An applicant for {opening} {answer}.",
)
_ANSWERS: Final = {
    "accept": "accepted the offer",
    "decline": "declined the offer",
    "withdraw": "withdrew the application",
}


FULL: Final = NoticeDeclaration(
    code="people.applications_full",
    label="An opening takes no more applications today",
    variables=("opening",),
    audiences=("person",),
    outside=(),
    sample={"opening": "Buyer"},
)
FULL_TEXT: Final = MessageText(
    FULL.code,
    "{opening} takes no more applications today",
    "{opening} takes no more applications today.",
)


def _tell_full(db: Session, tenant_id: UUID, opening: Any, today: Any) -> None:
    """Once a day for an opening: the key holds the day."""
    if people := recruitment.recruiter_persons(db, tenant_id, opening.id):
        raise_notice(
            db,
            tenant_id,
            FULL.code,
            key=f"{FULL.code}:{opening.id}:{today}",
            values={"opening": opening.title},
            audiences={"person": sorted(people)},
            now=datetime.now(UTC),
        )


def _tell_recruiters(db: Session, tenant_id: UUID, found: Any, said: str) -> None:
    opening = db.get(JobOpening, found.opening_id)
    people = recruitment.recruiter_persons(db, tenant_id, found.opening_id)
    if opening is None or not people:
        return
    raise_notice(
        db,
        tenant_id,
        ANSWERED.code,
        key=f"{ANSWERED.code}:{found.id}:{said}:{uuid4()}",
        values={"opening": opening.title, "answer": _ANSWERS[said]},
        audiences={"person": sorted(people)},
        now=datetime.now(UTC),
    )


def _written_by(db: Session, tenant_id: UUID, road: str) -> None:
    """Nobody signed in writes here: the history names the road."""
    set_audit_actor(db, actor_type="system", actor_label=road, tenant_id=tenant_id)


# -- the applicant's link ---------------------------------------------------


def _application(
    db: Session, tenant_id: UUID, record_id: UUID, *, lock: bool = False
) -> Any:
    """The application, while the company recruits and it is still seen."""
    query = select(JobApplication).where(
        JobApplication.tenant_id == tenant_id, JobApplication.id == record_id
    )
    found = db.scalar(query.with_for_update() if lock else query)
    if (
        found is None
        or not resolve(db, RECRUITING, tenant_id=tenant_id)
        or not resolve(db, RECRUITMENT_LINK, tenant_id=tenant_id)
        or found.destroyed_on is not None
        or (
            found.seen_until is not None
            and found.seen_until < work.day_of(db, tenant_id)
        )
    ):
        return None
    return found


def _there(db: Session, tenant_id: UUID, record_id: UUID) -> Any:
    """For the address alone. The kernel reads no address as a changed one, ends
    the link and writes to the applicant, so switches and days don't count here:
    `_application` rules what is seen and done."""
    return db.scalar(
        select(JobApplication).where(
            JobApplication.tenant_id == tenant_id,
            JobApplication.id == record_id,
            JobApplication.destroyed_on.is_(None),
        )
    )


def _offer(db: Session, application: Any, *statuses: str) -> Any:
    return db.scalar(
        select(JobOffer)
        .where(
            JobOffer.tenant_id == application.tenant_id,
            JobOffer.application_id == application.id,
            JobOffer.status.in_(statuses),
        )
        .with_for_update()
    )


def _waiting(db: Session, application: Any) -> Any:
    offer = _offer(db, application, "sent")
    if offer is None or application.status != "chosen":
        return None
    if offer.valid_until is not None and offer.valid_until < work.day_of(
        db, application.tenant_id
    ):
        return None
    return offer


def _stands(db: Session, application: Any) -> str:
    """In the applicant's words: never where they are among the others."""
    if application.status == "hired":
        return "You were taken on"
    if application.status == "not_taken":
        return "Closed"
    if application.status == "withdrawn":
        return "You withdrew it"
    if _waiting(db, application) is not None:
        return "An offer waits for your answer"
    if _offer(db, application, "accepted") is not None:
        return "You said yes to the offer"
    return "We have it"


def _shown(
    db: Session, tenant_id: UUID, record_id: UUID
) -> Mapping[str, object] | None:
    found = _application(db, tenant_id, record_id)
    if found is None:
        return None
    return {"name": found.name, "status": _stands(db, found)}


def _typed(db: Session, tenant_id: UUID, record_id: UUID) -> str | None:
    found = _there(db, tenant_id, record_id)
    return None if found is None else found.email or None


def _held(db: Session, tenant_id: UUID, record_id: UUID) -> HeldAddress | None:
    """The address of the application, which nobody can change."""
    found = _there(db, tenant_id, record_id)
    if found is None or not found.email:
        return None
    since = found.created_at
    return HeldAddress(
        found.email, since if since.tzinfo else since.replace(tzinfo=UTC)
    )


def _choices(db: Session, tenant_id: UUID, record_id: UUID) -> list[tuple[str, str]]:
    found = _application(db, tenant_id, record_id)
    if found is None:
        return []
    said = []
    # the offer's own id: one made since they looked is not answered unseen
    if (offer := _waiting(db, found)) is not None:
        what = f"the offer to start on {offer.starts_on}"
        said = [
            (f"accept:{offer.id}", f"Accept {what}"),
            (f"decline:{offer.id}", f"Decline {what}"),
        ]
    if found.status in recruitment.LIVE:
        said.append(("withdraw", "Withdraw my application"))
    return said


def _chosen(
    db: Session, tenant_id: UUID, record_id: UUID, said: Mapping[str, str]
) -> LinkDone:
    found = _application(db, tenant_id, record_id, lock=True)
    choice = said.get("choice", "")
    offered = {code for code, _ in _choices(db, tenant_id, record_id)}
    if found is None or choice not in offered:
        raise LinkRefused(T("people.link.over", "That can't be done any more."))
    _written_by(db, tenant_id, "Applicant's link")
    if choice == "withdraw":
        recruitment.follow(db, found, "withdraw", "withdrawn", _BY_LINK)
        while offer := _offer(db, found, "draft", "sent", "accepted"):
            recruitment.follow(db, offer, "withdraw", "withdrawn", _BY_LINK)
        words = T("people.link.withdrawn", "Your application is withdrawn.")
    else:
        offer = _waiting(db, found)
        offer.answered_on = work.day_of(db, tenant_id)
        step, to = (
            ("accept", "accepted")
            if choice.startswith("accept:")
            else ("decline", "declined")
        )
        recruitment.follow(db, offer, step, to, _BY_LINK)
        words = T("people.link.answered", "Your answer is kept.")
    _tell_recruiters(db, tenant_id, found, choice.partition(":")[0])
    db.flush()
    return LinkDone(words)


def _offer_file(
    db: Session, tenant_id: UUID, record_id: UUID
) -> tuple[bytes, str] | None:
    found = _application(db, tenant_id, record_id)
    offer = None if found is None else _offer(db, found, "sent", "accepted")
    if offer is None:
        return None
    lines = [
        ("Starts", offer.starts_on),
        ("Contract ends", offer.ends_on),
        ("Notice days", offer.notice_days),
        ("Pay", offer.pay),
        ("Terms", offer.terms),
        ("Answer by", offer.valid_until),
    ]
    text = "".join(
        f"{label}: {value}\n" for label, value in lines if value not in (None, "")
    )
    return text.encode(), "text/plain; charset=utf-8"


PURPOSE: Final = LinkPurpose(
    code="people.job_application",
    title=T("people.link.application", "Your application"),
    right="people.job_application.change",
    kind="job_application",
    fields=("name", "status"),
    show=_shown,
    address_of=_held,
    enquiry_address=_typed,
    act=LinkAct(
        T("people.link.send", "Send"),
        _chosen,
        fields=(
            ("choice", T("people.link.choice", "What do you want to do?"), "choice"),
        ),
        choices={"choice": _choices},
        changed=T(
            "people.link.changed", "This offer has changed: here is how it stands."
        ),
    ),
    documents={"offer": (T("people.link.offer", "The offer"), _offer_file)},
    days=30,
)


def _send_link(
    db: Session, application: Any, *, by: UUID | None, key: str, first: str
) -> None:
    """One mail holding only the link, never anything the applicant wrote."""
    tenant_id = application.tenant_id
    token = where = ""
    base = outside_address(db, tenant_id, "/")
    switched = resolve(db, RECRUITMENT_LINK, tenant_id=tenant_id)
    if by is not None and not switched:
        raise ConflictError("The applicant's link is switched off.", code="blocked")
    if switched and base.startswith(("https://", "http://")):
        try:
            path = access_links.make_link(
                db,
                tenant_id=tenant_id,
                purpose=PURPOSE.code,
                record_id=application.id,
                by=by,
            )
        except LinkError as exc:
            if by is not None:
                raise ConflictError(str(exc), code="blocked") from exc
        else:
            where, _, token = path.partition("#")
    if by is not None and not token:
        raise ConflictError("Set the app's own address first.", code="blocked")
    text = first
    secret: dict[str, Any] = {}
    if token:
        text += (
            "\nOpen this link to see how it stands. A code is sent to this address "
            f"first.\n{base.rstrip('/')}{where}#{{secret}}\n"
        )
        secret = {
            "secret": token,
            "secret_until": datetime.now(UTC) + timedelta(days=PURPOSE.days),
        }
    create_dispatch(
        db,
        tenant_id,
        idempotency_key=key,
        on_conflict="return_existing",
        channel="email",
        category="account.access",
        address=application.email,
        subject="Your application",
        text=text,
        template_provenance="people:recruitment",
        **secret,
    )


def send_their_link(
    ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]
) -> None:
    recruitment.switched_on(ctx)
    found = recruitment.applies(ctx, UUID(str(record_id)))
    _send_link(
        ctx.db,
        found,
        by=UUID(ctx.actor_id),
        key=f"job-link:{found.id}:{ctx.now.isoformat()}",
        first="About your application.",
    )


LINK_ACTIONS: Final = (
    action(
        "send_link",
        T("people.action.send_applicant_link", "Send their link"),
        "people.job_application.change",
        send_their_link,
        confirm=T(
            "people.action.send_applicant_link.effect",
            "A link goes to the address on the application.",
        ),
    ),
)


# -- publishing -------------------------------------------------------------


def publish(ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]) -> None:
    recruitment.switched_on(ctx)
    opening = recruitment.theirs(ctx, UUID(str(record_id)))
    if not resolve(ctx.db, RECRUITMENT_PUBLIC, tenant_id=ctx.tenant_id):
        raise ConflictError("The public page is switched off.", code="blocked")
    if opening.status != "open":
        raise ConflictError("Open the opening first.", code="blocked")
    opening.public = True
    ctx.db.flush()


def unpublish(
    ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]
) -> None:
    opening = recruitment.theirs(ctx, UUID(str(record_id)))
    opening.public = False
    ctx.db.flush()


PUBLISH_ACTIONS: Final = (
    action(
        "publish",
        T("people.action.publish_opening", "Put on the public page"),
        "people.job_opening.publish",
        publish,
        confirm=T(
            "people.action.publish_opening.effect",
            "Anybody can then read it and apply until its closing day.",
        ),
    ),
    action(
        "unpublish",
        T("people.action.unpublish_opening", "Take off the public page"),
        "people.job_opening.publish",
        unpublish,
        confirm=T(
            "people.action.unpublish_opening.effect",
            "Nobody can apply on the public page any more.",
        ),
    ),
)


# -- the public page --------------------------------------------------------


def _accepting(db: Session, tenant_id: UUID) -> Any:
    """The openings somebody may apply to now; ``None`` while either switch is
    off."""
    if not resolve(db, RECRUITING, tenant_id=tenant_id) or not resolve(
        db, RECRUITMENT_PUBLIC, tenant_id=tenant_id
    ):
        return None
    return select(JobOpening).where(
        JobOpening.tenant_id == tenant_id,
        JobOpening.public.is_(True),
        JobOpening.status == "open",
        JobOpening.closes_on >= work.day_of(db, tenant_id),
    )


def questions_of(opening: Any) -> list[str]:
    said = (opening.questions or "").splitlines()
    return [line.strip() for line in said if line.strip()][:5]


def agreed_words(days: int) -> str:
    return (
        "I agree that what I send is kept for this opening. For "
        f"{days} days after it closes the people who recruit see it; after that "
        "they no longer do."
    )


def thanks(per_address: int) -> str:
    """The same for every sender: it says the rule, never whether it applied."""
    return (
        f"Sent. From one e-mail address we keep at most {per_address} "
        "applications for an opening; a later one is not kept."
    )


#: The page takes one file with an application.
FILES_A_PAGE_TAKES: Final = 1
#: What the typed fields may take beside the files, however they are encoded.
TYPED_BYTES: Final = 512 * 1024
_MB: Final = 1024 * 1024
#: Signs that turn the reading direction round.
_TURNING: Final = frozenset(
    "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)


class FileRefused(Exception):
    """The file can't be kept, whoever sends it."""


def files_taken() -> bool:
    road = record_files_road()
    return road is not None and road.add is not None


def _keep_file(db: Session, tenant_id: UUID, record_id: UUID, content: bytes) -> UUID:
    """By the files' own road: the type from the bytes, no name kept, the kinds
    and the size of the files settings. The applicant is nobody here, so the
    application stands as who added it."""
    road = record_files_road()
    assert road is not None and road.add is not None
    who: Any = SimpleNamespace(
        db=db,
        tenant_id=tenant_id,
        actor_id=str(record_id),
        now=datetime.now(UTC),
    )
    return road.add(
        who, "people.job_application", record_id, (content,), lambda lock: None
    )


def most_mb(db: Session, tenant_id: UUID) -> int:
    """The largest file the page takes: the lower of the recruiting setting and
    what the files settings allow for a file a person adds."""
    most = int(resolve(db, RECRUITMENT_FILE_MB, tenant_id=tenant_id))
    try:
        files = get_spec(SettingDomain("files"), "files.own_record.max_bytes")
    except KeyError:  # files are not composed
        return most
    return min(most, max(1, int(resolve(db, files, tenant_id=tenant_id)) // _MB))


def _try_file(db: Session, tenant_id: UUID, content: bytes) -> None:
    """Every sender's file is tried the same and undone, before anything says
    whether this address applied already."""
    road = record_files_road()
    assert road is not None
    if len(content) > (most := most_mb(db, tenant_id)) * 1024 * 1024:
        raise FileRefused(f"It is larger than {most} MB.")
    trial = db.begin_nested()
    try:
        file_id = _keep_file(db, tenant_id, uuid4(), content)
        drop = road.discard
        if drop is not None:
            who: Any = SimpleNamespace(db=db, tenant_id=tenant_id)
            after = drop(who, file_id)
            after()
    except ConflictError as refused:
        raise FileRefused(str(refused)) from None
    finally:
        trial.rollback()


def take(
    db: Session,
    tenant_id: UUID,
    opening_id: UUID,
    given: Mapping[str, str],
    content: bytes = b"",
) -> bool:
    """Keeps the application, or counts it as not kept. False: the opening takes
    no more today, whoever sends. The opening's row is locked, so the limits
    hold."""
    accepting = _accepting(db, tenant_id)
    if accepting is None:
        return False
    _written_by(db, tenant_id, "Public page")
    content = content if files_taken() else b""
    if content:
        # before the lock: a slow store holds up nobody else
        _try_file(db, tenant_id, content)
    opening = db.scalar(accepting.where(JobOpening.id == opening_id).with_for_update())
    if opening is None:
        return False
    email = given["email"].strip().lower()[:254]
    today = work.day_of(db, tenant_id)
    kept = (
        select(func.count())
        .select_from(JobApplication)
        .where(
            JobApplication.tenant_id == tenant_id,
            JobApplication.opening_id == opening.id,
        )
    )
    from_address = db.scalar(kept.where(func.lower(JobApplication.email) == email))
    # what staff entered doesn't use up the page's day
    today_from_page = db.scalar(
        kept.where(
            JobApplication.agreed_on == today,
            JobApplication.agreed_words.is_not(None),
        )
    )
    most_each = int(resolve(db, RECRUITMENT_PER_ADDRESS, tenant_id=tenant_id))
    most_a_day = int(resolve(db, RECRUITMENT_PER_DAY, tenant_id=tenant_id))
    full = (today_from_page or 0) >= most_a_day
    if full or (from_address or 0) >= most_each:
        opening.not_kept = (opening.not_kept or 0) + 1
        db.flush()
        if full:
            _tell_full(db, tenant_id, opening, today)
        return not full
    days = int(resolve(db, RECRUITMENT_KEPT_DAYS, tenant_id=tenant_id))
    answers = "\n\n".join(
        f"{asked}\n{given.get(f'q{n}', '').strip()[:2000]}"
        for n, asked in enumerate(questions_of(opening))
    )
    application = JobApplication(
        id=uuid4(),
        tenant_id=tenant_id,
        opening_id=opening.id,
        employee_id=db.scalar(
            select(Employee.id)
            .join(Party, Party.id == Employee.party_id)
            .where(Employee.tenant_id == tenant_id, func.lower(Party.email) == email)
        ),
        name=given["name"].strip()[:160],
        email=email,
        phone=given.get("phone", "").strip()[:40] or None,
        letter=given.get("letter", "").strip()[:5000] or None,
        answers=answers or None,
        agreed_on=today,
        agreed_days=days,
        agreed_words=agreed_words(days),
        status="new",
    )
    db.add(application)
    db.flush()
    try:
        with db.begin_nested():
            _send_link(
                db,
                application,
                by=None,
                # once a day for one address, however often it applies
                key=f"job-received:{sha256(email.encode()).hexdigest()[:32]}:{today}",
                first="We have your application.",
            )
    except Exception as error:  # the page's answer is the same either way
        logger.error("application mail not queued: %s", type(error).__name__)
    if content:
        try:
            _keep_file(db, tenant_id, application.id, content)
        except ConflictError as refused:
            raise FileRefused(str(refused)) from None
    if (today_from_page or 0) + 1 >= most_a_day:
        _tell_full(db, tenant_id, opening, today)
    return True


def well_said(given: Mapping[str, str]) -> bool:
    """A name, an address shaped as one, the yes, and no control signs. A
    letter pasted from a word processor keeps its spaces and joiners."""
    email = given.get("email", "").strip()
    local, _, host = email.partition("@")
    return bool(
        given.get("name", "").strip()
        # one line, and nothing that turns the reading round
        and not any(
            unicodedata.category(c) in ("Cc", "Zl", "Zp") or c in _TURNING
            for c in given.get("name", "").strip()
        )
        and local
        and "." in host
        # nothing unseen in an address: no space, line break or hidden sign
        and email.isprintable()
        and not any(c.isspace() for c in email)
        and given.get("agree")
    ) and not any(
        unicodedata.category(c) == "Cc" and c not in "\r\n\t"
        for c in "".join(given.values())
    )


def _page(request: Request, status: int = 200, **values: Any) -> HTMLResponse:
    environment = jinja2.Environment(
        loader=jinja2.ChoiceLoader(
            [
                jinja2.FileSystemLoader(_HERE / "templates" / "recruiting"),
                jinja2.FileSystemLoader(template_dir()),
            ]
        ),
        autoescape=True,
    )
    text = environment.get_template("apply.html").render(
        csrf_token=getattr(request.state, "csrf_token", ""), **values
    )
    return HTMLResponse(text, status_code=status, headers=_HEADERS)


def _gone(request: Request) -> HTMLResponse:
    return _page(request, 404, state="told", title=_CLOSED, message="")


def _before_the_form(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> None:
    """Before anything sent is read: the page is open, and what comes is no
    larger than the files it takes and the typed fields."""
    if request.method != "POST":
        return
    if _accepting(db, tenant.id) is None:
        raise HTTPException(404, _CLOSED)
    files = FILES_A_PAGE_TAKES if files_taken() else 0
    most = files * most_mb(db, tenant.id) * _MB + TYPED_BYTES
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > most:
        raise HTTPException(413, "What you sent is too large. Nothing was kept.")


async def _form(request: Request) -> FormData:
    return await request.form()


router = APIRouter(
    prefix="/apply",
    include_in_schema=False,
    # in this order: the form is first read where its proof is checked
    dependencies=[Depends(_before_the_form), Depends(require_csrf)],
)


@router.get("", response_model=None)
def listed(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    accepting = _accepting(db, tenant.id)
    if accepting is None:
        return _gone(request)
    openings = db.scalars(accepting.order_by(JobOpening.title)).all()
    return _page(request, state="list", title="Openings", openings=openings)


def _asking(
    request: Request,
    db: Session,
    opening: Any,
    values: Mapping[str, str],
    refused: bool = False,
    why: str = "",
) -> Response:
    days = int(resolve(db, RECRUITMENT_KEPT_DAYS, tenant_id=opening.tenant_id))
    return _page(
        request,
        422 if refused else 200,
        state="asking",
        title=opening.title,
        opening=opening,
        questions=questions_of(opening),
        words=agreed_words(days),
        values=values,
        refused=refused,
        why=why,
        files=files_taken(),
        most_mb=most_mb(db, opening.tenant_id),
    )


def _open_one(db: Session, tenant_id: UUID, opening_id: UUID) -> Any:
    accepting = _accepting(db, tenant_id)
    if accepting is None:
        return None
    return db.scalar(accepting.where(JobOpening.id == opening_id))


@router.get("/{opening_id}", response_model=None)
def shown(
    request: Request,
    opening_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    opening = _open_one(db, tenant.id, opening_id)
    if opening is None:
        return _gone(request)
    return _asking(request, db, opening, {})


@router.post("/{opening_id}", response_model=None)
def sent(
    request: Request,
    opening_id: UUID,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    opening = _open_one(db, tenant.id, opening_id)
    if opening is None:
        return _gone(request)
    given = {
        name: value[:5000] for name, value in form.items() if isinstance(value, str)
    }
    if not well_said(given):
        return _asking(request, db, opening, given, refused=True)
    most = int(resolve(db, RECRUITMENT_PER_VISITOR, tenant_id=tenant.id))
    try:
        over = public_page_over_limit(
            request, "apply", ((f"{opening.id}:{{address}}", most, 86400),)
        )
    except AccountAttemptUnavailable:
        return _page(
            request, 503, state="told", title=opening.title, message=_NOT_TODAY
        )
    sent_file = form.get("file")
    content = (
        # one byte over says it is too large; no more is read
        sent_file.file.read(most_mb(db, tenant.id) * 1024 * 1024 + 1)
        if isinstance(sent_file, UploadFile)
        else b""
    )
    try:
        taken = not over and take(db, tenant.id, opening.id, given, content)
    except FileRefused as refused:
        db.rollback()
        return _asking(
            request, db, _open_one(db, tenant.id, opening_id), given, True, str(refused)
        )
    db.commit()
    if not taken:
        return _page(
            request, 429, state="told", title=opening.title, message=_NOT_TODAY
        )
    each = int(resolve(db, RECRUITMENT_PER_ADDRESS, tenant_id=tenant.id))
    return _page(request, state="told", title=opening.title, message=thanks(each))
