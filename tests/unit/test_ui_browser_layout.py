"""Runs the shared list browser check on the showcase (skipped without a browser)."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from tools.ui_showcase import server

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "packages/dotmac-ui/tests/browser/list-layout.cjs"
)


def test_the_shared_list_holds_at_every_size() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("run browser/run.sh: node is not installed")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        env = {**os.environ, "BASE": f"http://127.0.0.1:{httpd.server_address[1]}"}
        done = subprocess.run(  # noqa: S603
            [node, str(SCRIPT)], env=env, capture_output=True, text=True, timeout=300
        )
    finally:
        httpd.shutdown()
    if done.returncode == 77:
        pytest.skip(f"run browser/run.sh: {done.stdout.strip()}")
    assert done.returncode == 0, done.stdout + done.stderr


def test_every_figure_opens_its_list_and_the_list_opens_the_preview() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("run browser/run.sh: node is not installed")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        env = {**os.environ, "BASE": f"http://127.0.0.1:{httpd.server_address[1]}"}
        done = subprocess.run(  # noqa: S603
            [node, str(SCRIPT.with_name("two-clicks.cjs"))],
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )
    finally:
        httpd.shutdown()
    if done.returncode == 77:
        pytest.skip(f"run browser/run.sh: {done.stdout.strip()}")
    assert done.returncode == 0, done.stdout + done.stderr


def test_800_settings_load_fast_and_are_found_by_search_group_and_filter() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("run browser/run.sh: node is not installed")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        env = {**os.environ, "BASE": f"http://127.0.0.1:{httpd.server_address[1]}"}
        done = subprocess.run(  # noqa: S603
            [node, str(SCRIPT.with_name("settings-scale.cjs"))],
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )
    finally:
        httpd.shutdown()
    if done.returncode == 77:
        pytest.skip(f"run browser/run.sh: {done.stdout.strip()}")
    assert done.returncode == 0, done.stdout + done.stderr


def _run_script(name: str, timeout: int = 600) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("run browser/run.sh: node is not installed")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        env = {**os.environ, "BASE": f"http://127.0.0.1:{httpd.server_address[1]}"}
        done = subprocess.run(  # noqa: S603
            [node, str(SCRIPT.with_name(name))],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    finally:
        httpd.shutdown()
    if done.returncode == 77:
        pytest.skip(f"run browser/run.sh: {done.stdout.strip()}")
    assert done.returncode == 0, done.stdout + done.stderr


def test_page_sort_tab_filter_search_columns_page_size_and_view_keep_each_other() -> (
    None
):
    _run_script("list-state.cjs")


def test_closing_a_preview_returns_focus_to_the_record_or_the_list() -> None:
    _run_script("preview-focus.cjs")


def test_every_page_fits_at_all_seven_widths() -> None:
    _run_script("all-pages.cjs")


def test_logos_keep_ratio_and_the_save_bar_and_form_cards_hold() -> None:
    _run_script("brand-and-form.cjs")
