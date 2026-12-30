"""Network inventory and topology case (finding N2): a port that a live link
uses, with no VLAN, is not retired, also while topology is switched off; on
restoration both ends are still linked. Expected to fail until repaired.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel.lists import FieldErrors
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.providers import switched_off

RIGHTS = frozenset(
    f"{module}.{right}"
    for module, rights in (
        ("network_inventory", ("network_site", "network_device", "device_port")),
        ("network_topology", ("network_link",)),
    )
    for name in rights
    for right in (f"{name}.read", f"{name}.change")
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J30")
def test_the_link_holds_the_port(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    code = held.run[:6]
    with cast.staff("network", RIGHTS) as ctx:
        given = {"code": f"s-{code}", "name": "Made-up mast", "site_kind": "pop"}
        make(ctx, held, f"{key}:site", "site", "network_site", given=given)
    for name in ("near", "far"):
        with cast.staff("network", RIGHTS) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "network_device",
                given={
                    "site_id": held.ids["site"],
                    "code": f"{name}-{code}",
                    "name": f"Made-up {name}",
                    "kind": "router",
                    "management_identity": f"mgmt-{name}-{code}",
                },
            )
            make(
                ctx,
                held,
                f"{key}:{name}:port",
                f"{name}_port",
                "device_port",
                given={"node_id": held.ids[name], "name": "ether1"},
            )
    with cast.staff("network", RIGHTS) as ctx:
        make(
            ctx,
            held,
            f"{key}:link",
            "link",
            "network_link",
            given={
                "left_ref": f"near-{code}",
                "right_ref": f"far-{code}",
                "left_port_id": held.ids["near_port"],
                "right_port_id": held.ids["far_port"],
            },
        )

    def refused(end: str, step: str) -> None:
        with pytest.raises(FieldErrors) as said:
            with cast.staff("network", RIGHTS) as ctx:
                on = {"on": ctx.now.date().isoformat()}
                act(ctx, held, step, end, "device_port", "retire", values=on)
        why = said.value.errors["on"]
        assert why.word.message_id.endswith("port_used"), why  # type: ignore[union-attr]

    for end in ("near_port", "far_port"):
        refused(end, f"{key}:{end}")
        with switched_off("network_topology"):  # the link's module off
            refused(end, f"{key}:{end}:off")
    with cast.staff("network", RIGHTS) as ctx:
        link = ctx.db.get(kind("network_link").model, held.ids["link"])
        assert link.left_port_id and link.right_port_id, "an end was lost"
        for end in ("near_port", "far_port"):
            port = ctx.db.get(kind("device_port").model, held.ids[end])
            assert port.retired_on is None, "a linked port is retired"
