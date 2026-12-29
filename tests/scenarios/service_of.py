"""The service record of a subscription, made by hand from it, as several walks
need before there is anything on the network to speak of."""

from __future__ import annotations

from uuid import UUID

from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast, sees
from tests.scenarios.roles import SERVICE_DESK


def make_service(cast: Cast, held: Held, key: str) -> UUID:
    with cast.staff("service desk", SERVICE_DESK) as ctx:
        make(
            ctx,
            held,
            f"{key}:service",
            "service",
            "service",
            given={"subscription": held.ids["subscription"], "address": ""},
        )
        sees(ctx, "service", held.ids["service"])
    return UUID(held.ids["service"])
