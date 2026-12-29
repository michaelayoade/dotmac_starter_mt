"""A chat opened from an advert says which advert; nothing else of it is taken."""

from dotmac_connector_meta_social import plugin as meta
from dotmac_connector_whatsapp import plugin as whatsapp


def test_whatsapp_takes_the_advert_id_only() -> None:
    said = {"referral": {"source_type": "ad", "source_id": "123", "ctwa_clid": "x"}}
    assert whatsapp._advert(said) == "123"
    assert whatsapp._advert({"referral": {"source_type": "post", "source_id": "1"}}) == ""
    assert whatsapp._advert({}) == ""


def test_messenger_takes_the_ad_id_only() -> None:
    said = {"referral": {"source": "ADS", "ad_id": "456", "ref": "r"}}
    assert meta._advert(said) == "456"
    assert meta._advert({"referral": {"source": "SHORTLINK", "ref": "r"}}) == ""
    assert meta._advert({}) == ""
