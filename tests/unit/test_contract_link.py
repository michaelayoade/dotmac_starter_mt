"""Signing a contract by one-time link: a code, one name, no person signed in."""

from __future__ import annotations

from uuid import uuid4

from dotmac_commercial_agreements import contract_link


def test_the_link_asks_a_code_and_signs_nobody_in() -> None:
    purpose = contract_link.SIGN
    assert purpose.code_asked and purpose.kind == "contract_version"
    assert purpose.fields == ("version", "body")
    assert purpose.act is not None
    assert purpose.act.person is None and purpose.act.commands == ()
    assert [name for name, _, _ in purpose.act.fields] == ["name"]


def test_without_the_composition_s_address_there_is_no_link() -> None:
    held, contract_link.SIGN_ADDRESS[:] = list(contract_link.SIGN_ADDRESS), []
    try:

        class Nothing:
            def get(self, *_: object) -> None:
                return None

        assert contract_link._address(Nothing(), uuid4(), uuid4()) is None  # type: ignore[arg-type]
    finally:
        contract_link.SIGN_ADDRESS[:] = held
