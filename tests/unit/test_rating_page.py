"""The rating link's page is the survey page's template, under its own address."""

from dotmac_surveys.screens import public


def test_each_page_posts_to_its_own_address() -> None:
    environment = public._environment().get_template("survey/page.html")
    for base in ("/survey", "/rating"):
        text = environment.render(
            csrf_token="t", base=base, state="open", title="Made up"
        )
        assert f'action="{base}/open"' in text
        assert f'src="{base}/page.js"' in text


def test_rating_mail_is_off_at_the_start() -> None:
    from dotmac_surveys.limits import RATING_MAIL

    assert RATING_MAIL.default is False
