"""The sign-in page and the staff shell draw the saved logo when the brand has one."""

from __future__ import annotations

from pathlib import Path

import dotmac_staff_workspace.signin
import dotmac_ui
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

LOGIN = Path(dotmac_staff_workspace.signin.__file__).parent / "templates" / "login.html"


def render_login(brand: dict[str, str]) -> str:
    env = Environment(
        loader=ChoiceLoader(
            [
                DictLoader(
                    {
                        "login.html": LOGIN.read_text(),
                        "staff_auth/_document.html": (
                            LOGIN.parent / "_document.html"
                        ).read_text(),
                    }
                ),
                FileSystemLoader(str(dotmac_ui.template_dir())),
            ]
        ),
        autoescape=True,
    )
    return env.get_template("login.html").render(
        brand=brand,
        surface=type("S", (), {"login_path": "/admin/login"})(),
        csrf_token="t",
        next_url="",
        error=None,
        extra_stylesheets=(),
    )


def test_the_sign_in_page_shows_the_logo_when_the_brand_has_one() -> None:
    page = render_login({"name": "Acme", "logo_url": "/branding/logo?v=5"})
    assert "/branding/logo?v=5" in page and 'alt="Acme"' in page


def test_the_sign_in_page_shows_the_name_once_without_a_logo() -> None:
    page = render_login({"name": "Acme", "logo_url": ""})
    assert "<img" not in page and page.count("Acme") == 2  # title tag and heading


def test_the_menu_draws_the_dark_logo_first_because_its_sidebar_is_dark() -> None:
    import dotmac_staff_workspace

    shell = (
        Path(dotmac_staff_workspace.__file__).parent / "templates" / "shell.html"
    ).read_text()
    assert '"logo_url": brand.logo_dark_url or brand.logo_url' in shell
