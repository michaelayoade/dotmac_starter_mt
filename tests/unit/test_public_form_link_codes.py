"""A public form takes the codes of its link to the module that reads it."""

from dotmac_forms.link_codes import carried

HOSTS = {"site.example"}


def test_a_page_elsewhere_is_not_kept() -> None:
    assert carried({"p": "https://other.example/x"}, "", hosts=HOSTS) == {}
    assert carried({}, "https://site.example.other.example/", hosts=HOSTS) == {}


def test_the_link_says_campaign_advert_and_page() -> None:
    query = {"c": "Xmas-26", "a": "ad_12:3", "p": "https://site.example/offers"}
    assert carried(query, "", hosts=HOSTS) == {
        "campaign_code": "xmas-26",
        "advert_ref": "ad_12:3",
        "page_ref": "https://site.example/offers",
    }


def test_no_personal_data_rides_along() -> None:
    query = {"c": "me@x.example", "a": "0800 000 000"}
    referrer = "https://user:pw@site.example/p?email=me@x.example#top"
    assert carried(query, referrer, hosts=HOSTS) == {
        "page_ref": "https://site.example/p"
    }


def test_what_is_no_web_page_is_left_out() -> None:
    assert carried({"p": "javascript:alert(1)"}, "", hosts=HOSTS) == {}
    assert carried({}, "", hosts=HOSTS) == {}
