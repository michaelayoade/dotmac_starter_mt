"""A build's design versions and their issue, and the fibre tests taken at an
installation.

A design is drawn, sent for review and issued; issuing one replaces the earlier
issued version of the same code. A plant change names the issued design it was
built to.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel import record_kind
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    existing,
    flag,
    kept,
    kind,
    link,
    moment,
    none,
    path,
    quantity,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import loaded_resources, resource
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.module_choice import switched_off
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select

from dotmac_fiber_plant import plant_changes, settings
from dotmac_fiber_plant.models import Design, FibreTest

DRAFT: Final = "draft"
REVIEW: Final = "review"
ISSUED: Final = "issued"
REPLACED: Final = "replaced"
WITHDRAWN: Final = "withdrawn"

_SHOWN: Final = Use.LIST | Use.PAGE
_NAMED: Final = _SHOWN | Use.SEARCH
_PICKED: Final = _SHOWN | Use.FILTER
_EDIT: Final = Use.CREATE | Use.CHANGE
_CHANGE_DESIGN: Final = "fiber_plant.fibre_design.change"


def _word(code: str, said: str) -> LocalizedText:
    return LocalizedText(f"fiber_plant.{code}", said)


_NOT_NOW: Final = _word("refused.design_state", "This design cannot do that now")


def passes(power_dbm: Any, weakest: int) -> bool:
    return power_dbm is not None and power_dbm >= weakest


#: Partners have ``offered(db, tenant_id) -> [(ref, words)]``: what a design may
#: be drawn for. A ``ref`` is ``<record kind>:<id>``; only what the person may
#: read on that record's own page is offered.
BUILD_FOR: Final = "fiber_plant.build_requests"


def _offered(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    try:
        entries = active_contributions(BUILD_FOR)
    except ContributionError:
        return ()
    found = [
        (ref, words[:200])
        for entry in entries
        for ref, words in entry.target.offered(  # type: ignore[attr-defined]
            ctx.db, ctx.tenant_id
        )
    ]
    seen = _readable(ctx, [ref for ref, _ in found])
    return tuple((ref, words) for ref, words in found if ref in seen)


def _readable(ctx: ListContext, refs: Sequence[str]) -> set[str]:
    """Of these, those of a module that is on, which this person may read."""
    ids: dict[str, list[str]] = {}
    for ref in refs:
        code, _, record_id = ref.partition(":")
        ids.setdefault(code, []).append(record_id)
    seen: set[str] = set()
    for item in loaded_resources():
        if item.code not in ids or switched_off(item.model.__table__.schema):
            continue
        spec = item.kind.declared.spec
        if ctx.can(spec.read):
            records = spec.reader.records(ctx, ids[item.code])
            seen.update(f"{item.code}:{record_id}" for record_id in records)
    return seen


def _made_for(ctx: ListContext, values: Mapping[str, Any]) -> tuple[str, str]:
    """``(ref, words)`` of what was chosen; only what is offered is taken."""
    chosen = str(values.get("made_for") or "")
    if not chosen:
        return "", ""
    words = dict(_offered(ctx)).get(chosen)
    if words is None:
        raise ActionRefused(_NOT_NOW)
    return chosen, words


def _make_design(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    code = str(values.get("code") or "").strip()
    title = str(values.get("title") or "").strip()
    if not code or not title:
        raise ActionRefused(_NOT_NOW)
    last = ctx.db.scalar(
        select(func.max(Design.version)).where(
            Design.tenant_id == ctx.tenant_id, Design.code == code
        )
    )
    ref, words = _made_for(ctx, values)
    ctx.db.add(
        Design(
            id=record_id,
            tenant_id=ctx.tenant_id,
            code=code,
            version=(last or 0) + 1,
            title=title,
            for_ref=words,
            request_ref=ref or None,
            summary=values.get("summary") or None,
            route_path=values.get("route_path") or None,
            state=DRAFT,
            drawn_by_ref=ctx.actor_id,
        )
    )
    ctx.db.flush()
    return record_id


def _design(ctx: ListContext, record_id: UUID) -> Design:
    row = ctx.db.scalar(
        select(Design)
        .where(Design.tenant_id == ctx.tenant_id, Design.id == record_id)
        .with_for_update()
    )
    if row is None:
        raise ActionRefused(_NOT_NOW)
    return row


def _change_design(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    row = _design(ctx, record_id)
    if row.state != DRAFT:
        raise ActionRefused(_NOT_NOW)  # what was sent for review stays as sent
    for name, value in values.items():
        setattr(row, name, value)
    ctx.db.flush()


def _moving(code: str, label: str, start: tuple[str, ...], to: str) -> Any:
    def move(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        row = _design(ctx, record_id)
        if row.state not in start:
            raise ActionRefused(_NOT_NOW)
        if to == ISSUED:
            for other in ctx.db.scalars(
                select(Design).where(
                    Design.tenant_id == ctx.tenant_id,
                    Design.code == row.code,
                    Design.state == ISSUED,
                )
            ):
                other.state = REPLACED
            row.issued_at, row.issued_by_ref = ctx.now, ctx.actor_id
        row.state = to
        ctx.db.flush()

    return record_kind.action(
        code,
        _word(f"action.{code}", label),
        _CHANGE_DESIGN,
        move,
        confirm=_word(f"confirm.{code}", f"{label}?"),
        refusals=(_NOT_NOW,),
    )


_NOT_BUILT: Final = _word(
    "refused.as_built",
    "It takes an issued design with a route, two points that stand, a free cable"
    " code and one strand or more.",
)


def _as_built(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    person: Any = signed_in_person(ctx.db)
    mine = person is not None and str(person.id) == ctx.actor_id
    try:
        plant_changes.ask_as_built(
            ctx.db,
            tenant_id=ctx.tenant_id,
            change_id=uuid4(),
            design_id=record_id,
            new={
                name: str(values.get(asked) or "")
                for name, asked in (
                    ("code", "cable_code"),
                    ("name", "cable_name"),
                    ("start", "start"),
                    ("end", "end"),
                    ("strands", "strands"),
                )
            },
            why=str(values.get("why") or ""),
            actor_ref=ctx.actor_id,
            actor=UUID(ctx.actor_id) if mine else None,
            now=ctx.now,
        )
    except ValueError:
        raise ActionRefused(_NOT_BUILT) from None


def _accept_as_built() -> Any:
    def point(name: str, said: str) -> ActionField:
        return ActionField(
            name, _word(f"ask.{name}", said), "record", True, record="fibre_point"
        )

    return record_kind.action(
        "accept_as_built",
        _word("action.accept_as_built", "Accept as built"),
        plant_changes.CHANGE_PERMISSION,
        _as_built,
        ask=(
            ActionField(
                "cable_code", _word("ask.cable_code", "Cable code"), required=True
            ),
            ActionField(
                "cable_name", _word("ask.cable_name", "Cable name"), required=True
            ),
            ActionField(
                "strands",
                _word("ask.strands", "Strands"),
                "number",
                required=True,
                value_type="integer",
            ),
            point("start", "From point"),
            point("end", "To point"),
            ActionField("why", _word("ask.note", "Note"), max_length=240),
        ),
        refusals=(_NOT_BUILT,),
        confirm=_word(
            "confirm.accept_as_built",
            "Take the design's route into the plant as a cable?",
        ),
    )


def _make_test(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    spec = settings.INSTALL_WEAKEST_DBM
    weakest = int(resolve_value(ctx.db, spec.domain, spec.key, tenant_id=ctx.tenant_id))
    ctx.db.add(
        FibreTest(
            id=record_id,
            tenant_id=ctx.tenant_id,
            end_id=UUID(str(values["end_id"])),
            job_ref=str(values.get("job_ref") or "").strip(),
            wavelength_nm=values.get("wavelength_nm"),
            power_dbm=values.get("power_dbm"),
            passed=passes(values.get("power_dbm"), weakest),
            tested_at=ctx.now,
            tested_by_ref=ctx.actor_id,
        )
    )
    ctx.db.flush()
    return record_id


def declare() -> tuple[Any, Any]:
    """The two records' declarations; called once the fibre ends are declared,
    which a test links to."""
    audited(record=False)(Design)
    audited(record=False)(FibreTest)

    existing(
        Design,
        kind(
            "fibre_design",
            "Design",
            read="fiber_plant.fibre_design.read",
            change=_CHANGE_DESIGN,
            ends=kept("What was designed, and what became of it."),
            lifecycle=none("moved by its actions"),
            sees=EVERYONE_WITH_THE_RIGHT,
            title="title",
        ),
        forms=True,
        code=text("Number", 80, uses=_NAMED | Use.CREATE),
        version=whole("Version", uses=_SHOWN),
        title=text("Title", 200, uses=_NAMED | _EDIT),
        for_ref=text("For", 200, uses=_NAMED),
        request_ref=text("For record", 80, uses=Use.PAGE),
        summary=text("What is to be built", 2000, uses=Use.PAGE | _EDIT),
        route_path=path("Proposed route", uses=Use.PAGE | _EDIT),
        state=text("Status", 16, uses=_PICKED),
        drawn_by_ref=text("Drawn by", 200, uses=Use.PAGE),
        issued_by_ref=text("Issued by", 200, uses=Use.PAGE),
        issued_at=moment("Issued", uses=_PICKED | Use.SORT),
    )

    existing(
        FibreTest,
        kind(
            "fibre_test",
            "Fibre test",
            read="fiber_plant.fibre_test.read",
            change="fiber_plant.fibre_test.change",
            ends=kept("A measurement as it was taken."),
            lifecycle=none("as measured"),
            sees=EVERYONE_WITH_THE_RIGHT,
            title="job_ref",
        ),
        forms=True,
        end_id=link("strand_end", "Fibre end", uses=_PICKED | Use.CREATE),
        job_ref=text("Job", 200, uses=_NAMED | Use.CREATE),
        wavelength_nm=whole("Wavelength (nm)", uses=_SHOWN | Use.CREATE),
        power_dbm=quantity(
            "Power received (dBm)", minimum=None, uses=_SHOWN | Use.CREATE
        ),
        passed=flag("Passed", False, uses=_PICKED),
        tested_at=moment("Tested", uses=_SHOWN | Use.SORT),
        tested_by_ref=text("Tested by", 200, uses=Use.PAGE),
    )

    design = resource(
        Design,
        create=_make_design,
        ask=(
            ActionField(
                "made_for",
                _word("ask.made_for", "For (request or project)"),
                kind="select",
                options=_offered,
            ),
        ),
        change=_change_design,
        refusals=(_NOT_NOW,),
        actions=(
            _moving("submit", "Send for review", (DRAFT,), REVIEW),
            _moving("send_back", "Send back", (REVIEW,), DRAFT),
            _moving("issue", "Issue", (REVIEW,), ISSUED),
            _moving("withdraw", "Withdraw", (ISSUED,), WITHDRAWN),
            _accept_as_built(),
        ),
    )
    test = resource(FibreTest, create=_make_test, changes=False)
    return design, test
