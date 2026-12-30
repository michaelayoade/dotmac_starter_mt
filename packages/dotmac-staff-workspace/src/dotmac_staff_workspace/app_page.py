"""Starter's staff page inside an app that still has pages of its own.

The app says which links its menu holds; Starter draws the page. No markup or
script of the app reaches it, so it runs under Starter's own browser policy. An
app that has moved every page calls `install_workspace` instead: this one
refuses an app with nothing attached.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from contextvars import copy_context
from dataclasses import dataclass
from pathlib import Path
from threading import BoundedSemaphore, Event, Thread

from dotmac_kernel.errors import ERROR_PAGE_THREADS
from dotmac_kernel.host_app import MODULES_ATTR, host_request, module_links
from dotmac_kernel.templating import templates
from dotmac_ui.navigation import MenuView, NavEntry
from fastapi import FastAPI, Request

from dotmac_staff_workspace.install import local_path
from dotmac_staff_workspace.pages import PAGES_SURFACE

__all__ = [
    "AppPage",
    "SignInRenewal",
    "app_template_dir",
    "install_app_page",
    "module_entries",
]

_PAGE_ATTR = "staff_app_page"
_WAIT_ATTR = "staff_app_page_error_seconds"
#: Menus that error pages look up at one moment, each on a connection. No more are
#: drawn at once, so a full one means that earlier look-ups never came back.
_LOOKUPS = BoundedSemaphore(ERROR_PAGE_THREADS)
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SignInRenewal:
    """Where an open page renews the app's sign-in before it sends something.

    `path` is the app's own address: it answers a POST carrying the app's form
    token in `X-CSRF-Token` with 2xx and `X-Session-Expires-At`, or refuses. An
    app that renews on the server while it answers needs none of this.
    """

    path: str
    #: The app's form-token cookie, which its own scripts read.
    token_cookie: str
    #: When the present sign-in runs out, in epoch seconds.
    expires_at: int

    def __post_init__(self) -> None:
        NavEntry("renew", "renew", self.path)

    @property
    def seconds_left(self) -> int:
        return max(0, self.expires_at - int(time.time()))


@dataclass(frozen=True, slots=True)
class AppPage:
    """What the app puts on the staff page for one request."""

    menu: MenuView
    name: str
    sign_out_path: str
    renewal: SignInRenewal | None = None

    def __post_init__(self) -> None:
        # The menu entry's own rule: a local path and nothing else.
        NavEntry("sign_out", "sign_out", self.sign_out_path)


def module_entries(request: Request) -> tuple[NavEntry, ...]:
    """The attached pages the signed-in person may open, for the app's menu
    everywhere: in the `AppPage` and on the app's own pages. `request` is the
    app's own."""
    return tuple(
        NavEntry(item.code, item.label, local_path(item.href), item.order)
        for item in module_links(request)
    )


def app_template_dir() -> Path:
    """Holds `app_shell.html`, the facet's shell, and the frame of an error page,
    which falls back to the kernel's plain page."""
    return Path(__file__).parent / "app_templates"


def install_app_page(
    app: FastAPI,
    page: Callable[[Request], AppPage],
    *,
    error_menu_seconds: float = 1.0,
) -> None:
    """Call once, after `attach_modules`. `page` is given the app's own request.
    An error page waits `error_menu_seconds` for it and then does without."""
    modules = getattr(app.state, MODULES_ATTR, None)
    if modules is None:
        raise ValueError(
            "install_app_page is for an app that attached modules; an app of "
            "Starter pages only calls install_workspace"
        )
    # Home, search and Quick View come with the pages and read what only
    # `install_workspace` sets up: without it they could only fail.
    surfaces = getattr(modules.state, "web_surface_registry", None)
    mounted = any(
        s.contribution == PAGES_SURFACE for s in getattr(surfaces, "surfaces", ())
    )
    if mounted and getattr(modules.state, "staff_workspace", None) is None:
        raise ValueError(
            "the workspace's home, search and Quick View are composed: call "
            "install_workspace on the modules app before install_app_page"
        )
    setattr(modules.state, _PAGE_ATTR, page)
    setattr(modules.state, _WAIT_ATTR, error_menu_seconds)
    templates.env.globals["staff_app_page"] = _page_of
    templates.env.globals["staff_app_page_of_error"] = _page_of_error


def _page_of(request: Request) -> AppPage | None:
    page = getattr(request.app.state, _PAGE_ATTR, None)
    if page is None:
        return None
    if not hasattr(request.state, _PAGE_ATTR):
        setattr(request.state, _PAGE_ATTR, page(host_request(request)))
    return getattr(request.state, _PAGE_ATTR)


def _page_of_error(request: Request, status: int) -> AppPage | None:
    """The app's frame around an error, or nothing: an error page never fails."""
    # What the menu reads may be what is broken; a page's script drops the page.
    if status >= 500 or "hx-request" in request.headers:
        return None
    seconds = getattr(request.app.state, _WAIT_ATTR, None)
    if seconds is None or hasattr(request.state, _PAGE_ATTR):
        return _page_of(request)
    found: list[AppPage | None] = []
    done = Event()

    def look() -> None:
        try:
            found.append(_page_of(request))
        except Exception as error:
            logger.info("The menu of an error page failed: %s", type(error).__name__)
        finally:
            _LOOKUPS.release()
            done.set()

    if _LOOKUPS.acquire(blocking=False):
        # A database call cannot be broken off from here: it is left behind.
        Thread(target=copy_context().run, args=(look,), daemon=True).start()
        done.wait(seconds)
    if not done.is_set():
        logger.info("An error page did not wait longer for the menu")
    return found[0] if found else None
