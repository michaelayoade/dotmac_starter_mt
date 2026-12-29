"""A quote follows its lead to whoever two people became (D-591)."""

from types import SimpleNamespace
from uuid import UUID

from dotmac_sales.accept_link import _party
from dotmac_sales.service import lead_party

_OLD, _KEPT = UUID(int=1), UUID(int=2)


def _lead(party_id: UUID | None, kind: str = "party") -> SimpleNamespace:
    return SimpleNamespace(
        party_id=party_id, subject_kind=kind, subject_opaque_id=str(_OLD)
    )


def test_the_leads_person_wins_over_the_one_it_was_opened_for() -> None:
    assert lead_party(_lead(_KEPT)) == _KEPT
    assert _party(None, SimpleNamespace(customer_id=None, lead=_lead(_KEPT))) == _KEPT


def test_the_subject_is_asked_only_without_one() -> None:
    assert lead_party(_lead(None)) == _OLD
    assert lead_party(_lead(None, kind="other")) is None
    assert lead_party(None) is None
