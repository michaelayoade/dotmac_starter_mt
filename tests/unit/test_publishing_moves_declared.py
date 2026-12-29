"""A delivery and its attempts change state only along the module's one table."""

from __future__ import annotations

from dotmac_publishing.details import PublicationAttempt, PublicationDelivery
from dotmac_publishing.lifecycle import (
    DeliveryState,
    TransitionError,
    check_delivery_transition,
    delivery_moves,
)


def _allowed(held: DeliveryState, desired: DeliveryState) -> bool:
    try:
        check_delivery_transition(held, desired)
    except TransitionError:
        return False
    return True


def test_the_declared_moves_are_the_table_the_service_asks() -> None:
    declared = delivery_moves()
    for held in DeliveryState:
        for desired in DeliveryState:
            if held is not desired:
                said = desired.value in declared.get(held.value, ())
                assert said == _allowed(held, desired), (held, desired)


def test_both_records_declare_them_with_their_first_state() -> None:
    born = {
        PublicationDelivery: DeliveryState.PENDING,
        PublicationAttempt: DeliveryState.INTENT_PUBLISHED,
    }
    for model, first in born.items():
        life = model.__kind__.lifecycle
        assert (life.column, life.start) == ("state", first.value)
        assert dict(life.moves) == delivery_moves()
