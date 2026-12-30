"""The fibre is mapped from the exchange to a customer's premise: points, cables,
a splice, a splitter. A port is held for one order and not for a second, the
trace goes from the premise back to the exchange, a map point is corrected, and
a cut at the exchange end names the customer.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from uuid import UUID

import pytest
from dotmac_fiber_plant.models import Cable, SplitterPort, Strand, Structure, Trace
from dotmac_kernel.doctype_resource import save
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_assurance.models import Impact
from dotmac_pon_access.models import PonPort
from sqlalchemy import select

from tests.scenarios.equipment import assign, olt_with_ont
from tests.scenarios.journey import Held, Missing, act, carry_out, gap, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.running import paying_customer

OPERATOR = ("operator", "network_operator")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _new(
    cast: Cast,
    held: Held,
    key: str,
    name: str,
    code: str,
    given: Mapping[str, str],
) -> str:
    with cast.acting(*OPERATOR) as ctx:
        return make(ctx, held, f"{key}:{name}", name, code, given=dict(given))


def _point(cast: Cast, held: Held, key: str, name: str, sort: str) -> str:
    given = {
        "name": f"Made-up {name} {held.run[:6]}",
        "code": f"{name}-{held.run[:6]}",
        "kind": sort,
        "location_ref": f"place:{name}",
        "position": "",
    }
    return _new(cast, held, key, name, "fibre_point", given)


def _cable(cast: Cast, held: Held, key: str, name: str, a: str, b: str) -> UUID:
    """A two-strand cable with its strands; the first strand's id."""
    given = {
        "name": f"Made-up {name}",
        "code": f"{name}-{held.run[:6]}",
        "strand_count": "2",
        "start_structure_id": held.ids[a],
        "end_structure_id": held.ids[b],
        "route_ref": "",
    }
    cable = UUID(_new(cast, held, key, name, "cable", given))
    with cast.acting(*OPERATOR) as ctx:
        carry_out(ctx, Cable, "add_strands", cable, key=f"{key}:{name}:strands")
    with cast.acting(*OPERATOR) as ctx:
        first = ctx.db.scalars(
            select(Strand.id).where(Strand.cable_id == cable, Strand.ordinal == 1)
        ).one()
    held.ids[f"{name}_strand"] = str(first)
    return first


def _end(
    cast: Cast,
    held: Held,
    key: str,
    name: str,
    *,
    at: str,
    cable: str,
    port: str = "",
) -> str:
    with cast.acting(*OPERATOR) as ctx:
        given = {
            "structure_id": held.ids[at],
            "strand_id": held.ids[f"{cable}_strand"],
            "endpoint_ref": f"{name}-{held.run[:8]}",
            "evidence_ref": f"work:{name}:{held.run[:8]}",
            "occurred_at": ctx.now.strftime("%Y-%m-%dT%H:%M"),
            "splitter_port": "" if not port else held.ids[port],
        }
        return make(ctx, held, f"{key}:{name}", name, "strand_end", given=given)


@pytest.mark.journey("J30")
def test_the_fibre_to_a_premise_is_mapped(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service = paying_customer(cast, held, key)
    olt, serial = f"olt-{held.run[:8]}", f"ONT{held.run[:8]}".upper()
    olt_with_ont(cast, held, olt, serial)
    assign(cast, held, serial, service)

    for name, sort in (
        ("exchange", "building_entry"),
        ("closure", "closure"),
        ("splitter", "splitter"),
        ("premise", "building_entry"),
    ):
        _point(cast, held, key, name, sort)
    _cable(cast, held, key, "feeder", "exchange", "closure")
    _cable(cast, held, key, "branch", "closure", "splitter")
    _cable(cast, held, key, "drop", "splitter", "premise")
    for name, role, number in (
        ("in", "input", "1"),
        ("out", "output", "1"),
        ("spare", "output", "2"),
    ):
        given = {
            "structure_id": held.ids["splitter"],
            "role": role,
            "number": number,
            "label": f"{name} {number}",
        }
        _new(cast, held, key, name, "splitter_port", given)

    # the last output is held for one order: a second order doesn't get it
    with cast.acting(*OPERATOR) as ctx:
        carry_out(
            ctx,
            SplitterPort,
            "reserve",
            UUID(held.ids["out"]),
            key=f"{key}:first",
            values={"holder": "order one"},
        )
    # it is held already
    with (
        pytest.raises(ActionRefused, match=r"fiber_plant\.refused\.port_use"),
        cast.acting(*OPERATOR) as ctx,
    ):
        carry_out(
            ctx,
            SplitterPort,
            "reserve",
            UUID(held.ids["out"]),
            key=f"{key}:second",
            values={"holder": "order two"},
        )
    with cast.acting(*OPERATOR) as ctx:
        port = ctx.db.get(SplitterPort, UUID(held.ids["out"]))
        assert (str(port.use), port.reserved_for) == ("reserved", "order one")

    # a port taken out of use is retired, and can't be held for anybody
    with cast.acting(*OPERATOR) as ctx:
        carry_out(
            ctx,
            SplitterPort,
            "retire",
            UUID(held.ids["spare"]),
            key=f"{key}:spare",
            values={"on": ctx.now.date().isoformat()},
        )
    # it is retired
    with (
        pytest.raises(ActionRefused, match=r"fiber_plant\.refused\.port_use"),
        cast.acting(*OPERATOR) as ctx,
    ):
        carry_out(
            ctx,
            SplitterPort,
            "reserve",
            UUID(held.ids["spare"]),
            key=f"{key}:third",
            values={"holder": "order three"},
        )

    # the work done: the splice and the ends
    with cast.acting(*OPERATOR) as ctx:
        make(
            ctx,
            held,
            f"{key}:splice",
            "splice",
            "splice",
            given={
                "structure_id": held.ids["closure"],
                "left_strand_id": held.ids["feeder_strand"],
                "right_strand_id": held.ids["branch_strand"],
                "loss_db": "0.20",
                "evidence_ref": f"work:splice:{held.run[:8]}",
                "occurred_at": ctx.now.strftime("%Y-%m-%dT%H:%M"),
            },
        )
    _end(cast, held, key, "head", at="exchange", cable="feeder")
    _end(cast, held, key, "into", at="splitter", cable="branch", port="in")
    _end(cast, held, key, "outof", at="splitter", cable="drop", port="out")
    _end(cast, held, key, "home", at="premise", cable="drop")

    # a used port is not retired
    # a cable end is on it
    with (
        pytest.raises(ActionRefused, match=r"fiber_plant\.refused\.in_use"),
        cast.acting(*OPERATOR) as ctx,
    ):
        carry_out(
            ctx,
            SplitterPort,
            "retire",
            UUID(held.ids["out"]),
            key=f"{key}:retire",
            values={"on": ctx.now.date().isoformat()},
        )

    # the PON port is given its cable end; from the premise back to the exchange
    with cast.acting(*OPERATOR) as ctx:
        act(
            ctx,
            held,
            f"{key}:feeds",
            "port",
            "pon_port",
            "set_fibre_end",
            values={"end": held.ids["head"]},
        )
    with cast.acting(*OPERATOR) as ctx:
        make(
            ctx,
            held,
            f"{key}:trace",
            "trace",
            "strand_trace",
            given={"end_id": held.ids["home"]},
        )
    with cast.acting(*OPERATOR) as ctx:
        found = ctx.db.get(Trace, UUID(held.ids["trace"]))
        assert found.complete, found.found
        assert f"head-{held.run[:8]}" in found.found, found.found
        assert ctx.db.get(PonPort, UUID(held.ids["port"])).fibre_end_id == UUID(
            held.ids["head"]
        )

    # a map point is corrected by the desk, not by customer service
    item = kind("fibre_point")
    moved = {"position": "0.500000,0.500000"}
    for who, step in ((("agent", "agent"), "agent"), (OPERATOR, "moved")):
        refused = step == "agent"
        try:
            with cast.acting(*who) as ctx:
                version = item.kind.declared.spec.version.read(ctx, held.ids["premise"])
                save(
                    ctx,
                    item,
                    held.ids["premise"],
                    moved,
                    {},
                    version,
                    key=f"{key}:{step}",
                )
        except Exception:
            assert refused, "the operator could not correct the point"
        else:
            assert not refused, "customer service corrected the map"
    with cast.acting(*OPERATOR) as ctx:
        point = ctx.db.get(Structure, UUID(held.ids["premise"]))
        assert point.position == moved["position"], point.position

    # a cut at the exchange end names the customer
    with cast.acting(*OPERATOR) as ctx:
        make(
            ctx,
            held,
            f"{key}:cut",
            "cut",
            "incident",
            given={
                "summary": "Fibre cut",
                "severity": "critical",
                "affected": f"head-{held.run[:8]}",
            },
        )
    cast.run_job("network_assurance", "name_who_is_hit")
    with cast.acting(*OPERATOR) as ctx:
        hit = ctx.db.scalars(
            select(Impact.subject_ref).where(
                Impact.incident_id == UUID(held.ids["cut"])
            )
        ).all()
        assert str(service) in hit, "the customer on the fibre is not named"
    raise Missing(
        "the network map, not fully played:\n"
        + "\n".join(
            (
                gap("fiber plant", "areas drawn on the map as a layer of their own"),
                gap("fiber plant", "a port's dates and history shown on a page"),
                gap("fiber plant", "plant accepted as built from an issued design"),
                gap("network topology", "links the devices report themselves"),
            )
        )
    )
