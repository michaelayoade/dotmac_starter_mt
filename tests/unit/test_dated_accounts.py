"""An audience whose accounts run by the company's days is told the day by who
asks; without one, nothing is theirs. Written new, not run."""

from __future__ import annotations

from datetime import date
from uuid import uuid4

from dotmac_kernel.datasets import accounts_of, install_accounts


def test_the_caller_says_the_day() -> None:
    asked: list[object] = []

    def theirs(person_id: object, day: date) -> str:
        asked.append(day)
        return "theirs"

    install_accounts({"installer": theirs}, dated=("installer",))
    try:
        person, day = uuid4(), date(2026, 3, 1)
        assert accounts_of("installer", person, None, day) == "theirs"
        assert asked == [day]
        assert accounts_of("installer", person, None) is None
        assert accounts_of("installer", person, "owner", day) is None
    finally:
        install_accounts({})
