"""Nobody is asked to sign where there is no page to sign on."""

from uuid import UUID

import pytest
from dotmac_sales import signing_link


@pytest.mark.parametrize(("installed", "off"), [([], False), ([True], True)])
def test_no_page_asks_nobody(
    monkeypatch: pytest.MonkeyPatch, installed: list[bool], off: bool
) -> None:
    monkeypatch.setattr(signing_link, "_INSTALLED", installed)
    monkeypatch.setattr(signing_link, "switched_off", lambda _schema: off)
    monkeypatch.setattr(signing_link, "_terms", lambda *a: object())
    assert signing_link._signable(None, UUID(int=1)) is False
