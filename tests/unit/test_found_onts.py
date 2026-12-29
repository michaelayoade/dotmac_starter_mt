"""A found device is admitted only on a port of the OLT that sees it."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_pon_access import found
from dotmac_pon_access.service import PonAccessConflict


class _Db:
    def __init__(self, *answers: object) -> None:
        self.answers = list(answers)

    def scalar(self, query: object) -> object:
        return self.answers.pop(0)


def test_a_port_of_another_olt_is_refused() -> None:
    row = SimpleNamespace(state="found", olt_id=uuid4())
    port = SimpleNamespace(olt_id=uuid4())

    with pytest.raises(PonAccessConflict):
        found.admit_found(
            _Db(row, port),
            tenant_id=uuid4(),
            found_id=uuid4(),
            pon_port_id=uuid4(),
            registration_ref="1",
            now=None,
        )
