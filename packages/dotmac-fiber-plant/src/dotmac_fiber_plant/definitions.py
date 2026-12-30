"""Fibre points and cables.

Said beside the tables that exist (``doctype.existing``): lists and record
pages come from here. Records are made and changed by this module's commands,
a form, the API or an import writes them only through them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import record_kind
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.datasets import Use, Viewer
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    choice,
    day,
    existing,
    flag,
    kept,
    kind,
    link,
    moment,
    none,
    path,
    position,
    quantity,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_fiber_plant import plant_changes, service, settings, trace
from dotmac_fiber_plant.contracts import (
    PortUse,
    RecordSplice,
    RecordTermination,
    RegisterCable,
    RegisterStrand,
    RegisterStructure,
    StrandState,
    StructureKind,
)
from dotmac_fiber_plant.ends import RETIRE_CABLE, RETIRE_POINT, RETIRE_PORT
from dotmac_fiber_plant.installs import ISSUED, declare
from dotmac_fiber_plant.models import (
    Cable,
    Change,
    Design,
    FiberEvent,
    Splice,
    SplitterPort,
    Strand,
    Structure,
    Termination,
    Trace,
)

_SHOWN: Final = Use.LIST | Use.PAGE
_NAMED: Final = _SHOWN | Use.SEARCH
_PICKED: Final = _SHOWN | Use.FILTER
_PAGE: Final = Use.PAGE
_MADE: Final = Use.CREATE
_EDIT: Final = Use.CREATE | Use.CHANGE

# These modules keep their own event tables; no second history.
audited(record=False)(Structure)
audited(record=False)(Cable)
audited(record=False)(SplitterPort)
audited(record=False)(Strand)
audited(record=False)(Splice)
audited(record=False)(Termination)
audited(record=False)(Trace)
audited(record=False)(Change)
existing(
    Structure,
    kind(
        "fibre_point",
        "Fibre point",
        read="fiber_plant.fibre_point.read",
        change="fiber_plant.fibre_point.change",
        lifecycle=none("accepted through plant changes"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        plural="Fibre points",
        ends="retired_on",
    ),
    forms=True,
    name=text("Name", 160, uses=_NAMED | _EDIT),
    code=text("Code", 80, uses=_NAMED | _MADE),
    kind=text("Kind", 40, uses=_PICKED | _MADE),
    location_ref=text("Location", 200, uses=_PAGE | _EDIT),
    position=position("Map point", uses=_PAGE | _EDIT),
    retired_on=day("Retired on", uses=_PICKED, ends=True),
    capacity=whole("Room for cable ends", uses=_PAGE | Use.CHANGE),
)

existing(
    Cable,
    kind(
        "cable",
        "Cable",
        read="fiber_plant.cable.read",
        change="fiber_plant.cable.change",
        lifecycle=none("accepted through plant changes"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        plural="Cables",
        ends="retired_on",
    ),
    forms=True,
    name=text("Name", 160, uses=_NAMED | _EDIT),
    code=text("Code", 80, uses=_NAMED | _MADE),
    strand_count=whole("Strands", uses=_SHOWN | _MADE),
    start_structure_id=link("fibre_point", "From", uses=_PICKED | _MADE),
    end_structure_id=link("fibre_point", "To", uses=_PICKED | _MADE),
    route_ref=text("Route", 200, uses=_PAGE | _EDIT),
    route_path=path("Line on the map", uses=_PAGE | Use.CHANGE),
    retired_on=day("Retired on", uses=_PICKED, ends=True),
)

existing(
    SplitterPort,
    kind(
        "splitter_port",
        "Splitter port",
        read="fiber_plant.splitter_port.read",
        change="fiber_plant.splitter_port.change",
        lifecycle=none("fixed once fitted"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="label",
        plural="Splitter ports",
        ends="retired_on",
        same_record=("structure_id", "role", "number"),
    ),
    forms=True,
    label=text("Label", 80, uses=_NAMED | _EDIT),
    structure_id=link("fibre_point", "Splitter", uses=_PICKED | _MADE),
    role=text("Side", 8, uses=_PICKED | _MADE),
    number=whole("Number", uses=_SHOWN | _MADE),
    retired_on=day("Retired on", uses=_PICKED, ends=True),
    created_at=moment("Fitted", uses=_SHOWN),
    use=choice("Use", PortUse, default=PortUse.FREE, uses=_PICKED),
    reserved_for=text("Reserved for", 200, uses=_SHOWN),
)


existing(
    Strand,
    kind(
        "strand",
        "Strand",
        read="fiber_plant.strand.read",
        change="fiber_plant.strand.change",
        lifecycle=none("follows its splices and ends"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="label",
        plural="Strands",
        ends=kept("Part of its cable."),
    ),
    forms=True,
    label=text("Strand", 140, uses=_NAMED),
    cable_id=link("cable", "Cable", uses=_PICKED | _MADE),
    ordinal=whole("Number", uses=_SHOWN | _MADE),
    colour_code=text("Colour", 40, uses=_SHOWN | _MADE),
    state=choice("Status", StrandState, uses=_PICKED),
)

existing(
    Splice,
    kind(
        "splice",
        "Splice",
        read="fiber_plant.splice.read",
        change="fiber_plant.splice.change",
        lifecycle=none("a record of work done"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="evidence_ref",
        plural="Splices",
        ends=kept("Work done, with its evidence."),
    ),
    forms=True,
    evidence_ref=text("Work record", 240, uses=_NAMED | _MADE),
    structure_id=link("fibre_point", "At", uses=_PICKED | _MADE),
    left_strand_id=link("strand", "Strand", uses=_PICKED | _MADE),
    right_strand_id=link("strand", "Joined to", uses=_PICKED | _MADE),
    loss_db=quantity("Loss (dB)", uses=_SHOWN | _MADE),
    occurred_at=moment("Done at", uses=_SHOWN | _MADE),
)

existing(
    Termination,
    kind(
        "strand_end",
        "Strand end",
        read="fiber_plant.strand_end.read",
        change="fiber_plant.strand_end.change",
        lifecycle=none("a record of work done"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="endpoint_ref",
        plural="Strand ends",
        ends=kept("Work done, with its evidence."),
    ),
    forms=True,
    endpoint_ref=text("Ends on", 200, uses=_NAMED | _MADE),
    structure_id=link("fibre_point", "At", uses=_PICKED | _MADE),
    strand_id=link("strand", "Strand", uses=_PICKED | _MADE),
    evidence_ref=text("Work record", 240, uses=_SHOWN | _MADE),
    occurred_at=moment("Done at", uses=_SHOWN | _MADE),
)


def _word(code: str, said: str) -> LocalizedText:
    return LocalizedText(f"fiber_plant.{code}", said)


_NUMBER: Final = _word("refused.strand_number", "The cable has no free strand there")
_SPLICE: Final = _word(
    "refused.splice",
    "These two strands can't be joined there, or already are",
)
_END: Final = _word("refused.strand_end", "This strand can't end there")
_NONE_LEFT: Final = _word("refused.strands_there", "The cable has all its strands")


def _made(command: Any, refused: LocalizedText) -> Any:
    try:
        return command()
    except service.FiberPlantError:
        raise ActionRefused(refused) from None


def _make_strand(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    command = RegisterStrand(
        values["cable_id"], values["ordinal"], values["colour_code"]
    )
    return _made(
        lambda: service.register_strand(
            ctx.db, tenant_id=ctx.tenant_id, command=command
        ),
        _NUMBER,
    ).id


def _make_splice(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    command = RecordSplice(
        values["structure_id"],
        values["left_strand_id"],
        values["right_strand_id"],
        values.get("loss_db"),
        values["evidence_ref"],
        values["occurred_at"],
    )
    return _made(
        lambda: service.record_splice(ctx.db, tenant_id=ctx.tenant_id, command=command),
        _SPLICE,
    )


def _make_end(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    port = values.get("splitter_port") or None
    if port is not None:
        held = ctx.db.scalar(
            select(SplitterPort.structure_id).where(
                SplitterPort.tenant_id == ctx.tenant_id,
                SplitterPort.id == UUID(str(port)),
                SplitterPort.retired_on.is_(None),
            )
        )
        if held != UUID(str(values["structure_id"])):
            raise ActionRefused(_END)
    command = RecordTermination(
        values["structure_id"],
        values["strand_id"],
        values["endpoint_ref"],
        None if port is None else str(port),
        values["evidence_ref"],
        values["occurred_at"],
    )
    return _made(
        lambda: service.record_termination(
            ctx.db, tenant_id=ctx.tenant_id, command=command
        ),
        _END,
    )


def _add_strands(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Every number the cable has and no strand yet, coloured in order."""
    cable = ctx.db.scalar(
        select(Cable)
        .where(Cable.tenant_id == ctx.tenant_id, Cable.id == record_id)
        .with_for_update()
    )
    if cable is None or cable.retired_on is not None:
        raise ActionRefused(_NONE_LEFT)
    said = str(
        resolve_value(
            ctx.db,
            settings.FIBER_DOMAIN,
            settings.STRAND_COLOURS.key,
            tenant_id=ctx.tenant_id,
        )
    )
    colours = [part.strip()[:40] for part in said.split(",") if part.strip()]
    colours = colours or settings.STRAND_COLOURS.default.split(",")
    there = set(
        ctx.db.scalars(
            select(Strand.ordinal).where(
                Strand.tenant_id == ctx.tenant_id, Strand.cable_id == cable.id
            )
        )
    )
    missing = [n for n in range(1, cable.strand_count + 1) if n not in there]
    if not missing:
        raise ActionRefused(_NONE_LEFT)
    for number in missing:
        service.register_strand(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=RegisterStrand(
                cable.id, number, colours[(number - 1) % len(colours)]
            ),
        )


ADD_STRANDS: Final = record_kind.action(
    "add_strands",
    _word("action.add_strands", "Add its strands"),
    "fiber_plant.strand.change",
    _add_strands,
    confirm=_word("confirm.add_strands", "Add its strands?"),
    refusals=(_NONE_LEFT,),
)


def _make_point(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    command = RegisterStructure(
        values["code"],
        values["name"],
        StructureKind(values["kind"]),
        values["location_ref"],
    )
    made = service.register_structure(ctx.db, tenant_id=ctx.tenant_id, command=command)
    if point := values.get("position"):
        service.revise(
            ctx.db,
            tenant_id=ctx.tenant_id,
            model=Structure,
            record_id=made.id,
            changes={"position": point},
        )
    return made.id


def _make_cable(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    command = RegisterCable(
        values["code"],
        values["name"],
        values["strand_count"],
        values["start_structure_id"],
        values["end_structure_id"],
        values.get("route_ref"),
    )
    return service.register_cable(ctx.db, tenant_id=ctx.tenant_id, command=command).id


def _make_splitter_port(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    return service.add_splitter_port(
        ctx.db,
        tenant_id=ctx.tenant_id,
        structure_id=values["structure_id"],
        role=values["role"],
        number=values["number"],
        label=values["label"],
    )


_ASK: Final = _word(
    "refused.ask_change", "Approval is on: ask for this as a plant change"
)
_NOT_THIS: Final = _word(
    "refused.plant_change",
    "Say which record, what changes and why; it must still be there",
)


def _change(model: type) -> Any:
    def change(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        if plant_changes.approval_on(ctx.db, ctx.tenant_id):
            raise ActionRefused(_ASK)
        service.revise(
            ctx.db,
            tenant_id=ctx.tenant_id,
            model=model,
            record_id=record_id,
            changes=values,
        )

    return change


FIBRE_POINT: Final = resource(
    Structure,
    create=_make_point,
    change=_change(Structure),
    actions=(RETIRE_POINT,),
)
CABLE: Final = resource(
    Cable,
    create=_make_cable,
    change=_change(Cable),
    actions=(ADD_STRANDS, RETIRE_CABLE),
)
_NOT_SO: Final = _word("refused.port_use", "This port cannot be changed that way")


#: What a port's history calls each thing that happened to it.
_HAPPENED: Final = {
    "splitter_port_added": "Fitted",
    "port_reserved": "Reserved for",
    "port_released": "Released",
    "port_used": "Cable end put on it",
    "wording_changed": "Renamed",
    "port_retired": "Retired",
}
#: The most entries one port's page shows.
_HISTORY: Final = 20


def _port_history(
    db: Session, scope: Any, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, str]:
    """The newest things that happened to each port, one line each."""
    names = {
        f"{table}:{port}": port
        for port in ids
        for table in ("splitter_port", "splitter_ports")
    }
    found: dict[UUID, list[str]] = {}
    for ref, what, said, at in db.execute(
        select(
            FiberEvent.aggregate_ref,
            FiberEvent.event_type,
            FiberEvent.evidence_ref,
            FiberEvent.occurred_at,
        )
        .where(
            FiberEvent.tenant_id == scope.tenant_id,
            FiberEvent.aggregate_ref.in_(list(names)),
        )
        .order_by(FiberEvent.occurred_at.desc(), FiberEvent.id)
    ):
        lines = found.setdefault(names[ref], [])
        if len(lines) < _HISTORY:
            word = _HAPPENED.get(what, what)
            tail = f" {said}" if what in ("port_reserved", "wording_changed") else ""
            lines.append(
                f"{company_day(db, scope.tenant_id, at):%Y-%m-%d} {word}{tail}"
            )
    return {port: "; ".join(lines) for port, lines in found.items()}


def _reservation(code: str, label: str, *ask: ActionField) -> Any:
    def apply(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        holder = str(values.get("holder") or "") if ask else None
        try:
            service.set_port_reservation(
                ctx.db, tenant_id=ctx.tenant_id, port_id=record_id, holder=holder
            )
        except ValueError:
            raise ActionRefused(_NOT_SO) from None

    return record_kind.action(
        code,
        _word(f"action.{code}", label),
        "fiber_plant.splitter_port.change",
        apply,
        ask=ask,
        confirm=_word(f"confirm.{code}", f"{label}?"),
        refusals=(_NOT_SO,),
    )


SPLITTER_PORT: Final = resource(
    SplitterPort,
    computed=(computed("history", "History", _port_history),),
    create=_make_splitter_port,
    change=_change(SplitterPort),
    actions=(
        _reservation(
            "reserve",
            "Reserve",
            ActionField("holder", _word("ask.holder", "Reserved for"), "text", True),
        ),
        _reservation("release", "Release"),
        RETIRE_PORT,
    ),
)

STRAND: Final = resource(
    Strand, create=_make_strand, changes=False, refusals=(_NUMBER,)
)
SPLICE: Final = resource(
    Splice, create=_make_splice, changes=False, refusals=(_SPLICE,)
)
STRAND_END: Final = resource(
    Termination,
    create=_make_end,
    changes=False,
    ask=(
        ActionField(
            "splitter_port",
            _word("ask.splitter_port", "Splitter port"),
            "record",
            record="splitter_port",
            # a file has no column for it: the port is picked on the page
            from_file=False,
        ),
    ),
    refusals=(_END,),
)

DESIGN, FIBRE_TEST = declare()

existing(
    Trace,
    kind(
        "strand_trace",
        "Trace",
        read="fiber_plant.strand_trace.read",
        change="fiber_plant.strand_trace.change",
        lifecycle=none("as the joins stood"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="made_at",
        plural="Traces",
        fixed="Where a strand went when asked.",
        ends=kept("Where a strand went when it was asked."),
    ),
    forms=True,
    made_at=moment("Traced", uses=_SHOWN),
    end_id=link("strand_end", "From", uses=_PICKED | _MADE),
    complete=flag("Reaches the far end", default=False, uses=_PICKED),
    loss_db=quantity("Recorded loss (dB)", uses=_SHOWN),
    found=text("The way", 4000, uses=_PAGE),
)

existing(
    Change,
    kind(
        "plant_change",
        "Plant change",
        read="fiber_plant.plant_change.read",
        change=plant_changes.CHANGE_PERMISSION,
        lifecycle=none("moved by its approval"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="code",
        plural="Plant changes",
        ends=kept("What was changed, and who agreed."),
        never_from_file=(
            "Written when the work on the plant is done. Nobody has a file of these."
        ),
    ),
    forms=True,
    code=text("Number", 80, uses=_NAMED),
    asset_kind=text("Of", 20, uses=_PICKED | _MADE),
    operation=text("Do", 8, uses=_PICKED | _MADE),
    summary=text("Why", 240, uses=_SHOWN | _MADE),
    what=text("What changes", 1000, uses=_PAGE),
    requested_by_ref=text("Asked by", 200, uses=_PAGE),
    requested_at=moment("Asked", uses=_PICKED),
    state=text("Status", 24, uses=_PICKED),
    design_id=link("fibre_design", "Built to design", uses=_PICKED),
    decided_by_ref=text("Decided by", 200, uses=_PAGE),
    decided_at=moment("Decided", uses=_PAGE),
    decision_note=text("Note", 500, uses=_PAGE),
    accepted_at=moment("Applied", uses=_PICKED),
)


def _make_trace(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    end_id = UUID(str(values["end_id"]))
    held = ctx.db.scalar(
        select(Termination.id).where(
            Termination.tenant_id == ctx.tenant_id, Termination.id == end_id
        )
    )
    if held is None:
        raise ActionRefused(_END)
    found = trace.traced(ctx.db, ctx.tenant_id, end_id)
    ctx.db.add(
        Trace(
            id=record_id,
            tenant_id=ctx.tenant_id,
            end_id=end_id,
            made_at=ctx.now,
            complete=found.complete,
            loss_db=found.loss,
            found="\n".join(found.lines)[:4000],
        )
    )
    ctx.db.flush()
    return record_id


def _make_plant_change(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    kind_ = str(values.get("asset_kind") or "")
    picked = values.get(f"asset_{kind_}")
    if not picked:
        raise ActionRefused(_NOT_THIS)
    person: Any = signed_in_person(ctx.db)
    mine = person is not None and str(person.id) == ctx.actor_id
    design = values.get("design")
    if design and not ctx.db.scalar(
        select(Design.id).where(
            Design.tenant_id == ctx.tenant_id,
            Design.id == UUID(str(design)),
            Design.state == ISSUED,
        )
    ):
        raise ActionRefused(_NOT_ISSUED)
    try:
        plant_changes.ask(
            ctx.db,
            tenant_id=ctx.tenant_id,
            change_id=record_id,
            asset_kind=kind_,
            asset_id=UUID(str(picked)),
            operation=str(values.get("operation") or ""),
            new={name: str(values.get(f"new_{name}") or "").strip() for name in _NEW},
            why=str(values.get("summary") or ""),
            actor_ref=ctx.actor_id,
            actor=UUID(ctx.actor_id) if mine else None,
            now=ctx.now,
        )
    except service.FiberPlantError:
        raise ActionRefused(_NOT_THIS) from None
    if design:
        ctx.db.get(Change, record_id).design_id = UUID(str(design))
        ctx.db.flush()
    return record_id


_NOT_ISSUED: Final = _word("refused.not_issued", "Only an issued design is built to")
_NEW: Final = ("name", "label", "location_ref", "position", "route_ref")

STRAND_TRACE: Final = resource(
    Trace, create=_make_trace, changes=False, refusals=(_END,)
)
PLANT_CHANGE: Final = resource(
    Change,
    create=_make_plant_change,
    changes=False,
    ask=(
        *(
            ActionField(
                f"asset_{name}", _word(f"ask.asset_{name}", said), "record", record=name
            )
            for name, said in (
                ("fibre_point", "Fibre point"),
                ("cable", "Cable"),
                ("splitter_port", "Splitter port"),
            )
        ),
        *(
            ActionField(f"new_{name}", _word(f"ask.new_{name}", said), max_length=200)
            for name, said in (
                ("name", "New name"),
                ("label", "New label (splitter port)"),
                ("location_ref", "New location (point)"),
                ("position", "New map point (point)"),
                ("route_ref", "New route (cable)"),
            )
        ),
        ActionField(
            "design", _word("ask.design", "Design"), "record", record="fibre_design"
        ),
    ),
    refusals=(_NOT_THIS, _NOT_ISSUED),
)

RESOURCES: Final = (
    FIBRE_POINT,
    CABLE,
    SPLITTER_PORT,
    STRAND,
    SPLICE,
    STRAND_END,
    STRAND_TRACE,
    PLANT_CHANGE,
    DESIGN,
    FIBRE_TEST,
)
