"""The jobs page reads outcomes as badges and takes its title from the page."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import dotmac_ui
from dotmac_durable_timers.manifest import JOB_OUTCOME_VOCABULARY
from dotmac_durable_timers.web import template_dir
from dotmac_kernel.status_vocabulary import StatusVocabularyRegistry
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader, PrefixLoader

_LAYOUT = "{% block admin_content %}{% endblock %}"
_REGISTRY = StatusVocabularyRegistry([("durable_timers", JOB_OUTCOME_VOCABULARY)])


def _job(outcome: str | None, **overrides: object) -> SimpleNamespace:
    values = {
        "module_code": "mod",
        "job_code": f"job_{outcome}",
        "description": "d",
        "cadence": "daily",
        "paused": False,
        "next_due_at": None,
        "last_outcome": outcome,
        "last_run_at": datetime(2026, 1, 1, tzinfo=UTC),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _render(jobs: list[SimpleNamespace]) -> str:
    env = Environment(
        autoescape=True,
        loader=ChoiceLoader(
            [
                DictLoader({"layouts/admin.html": _LAYOUT}),
                PrefixLoader(
                    {"durable_timers": FileSystemLoader(str(template_dir()))},
                    delimiter="/",
                ),
                FileSystemLoader(str(dotmac_ui.template_dir())),
            ]
        ),
    )
    env.filters["local_datetime"] = lambda value: "when"
    env.globals["surface_url"] = lambda name, **kw: f"/x/{name}"
    env.globals["status_of"] = _REGISTRY.present
    template = env.get_template("durable_timers/admin/durable_timers/index.html")
    return template.render(
        page_title="Background jobs",
        surface=SimpleNamespace(shell=None),
        csrf_token="t",
        jobs=jobs,
        dead_letters=[],
    )


def test_outcomes_render_as_labelled_badges_not_stored_codes() -> None:
    html = _render(
        [_job("ok"), _job("failed"), _job("dead_letter"), _job("skipped_paused")]
    )
    for label in ("Succeeded", "Failed, will retry", "Stopped after retries"):
        assert label in html
    assert "Skipped (paused)" in html
    for stored in (">dead_letter<", ">skipped_paused<", "\n  dead_letter"):
        assert stored not in html
    assert "dmui-status-badge--negative" in html


def test_a_job_that_never_ran_reads_never_run() -> None:
    html = _render([_job(None, last_run_at=None)])
    assert "Never run" in html
    assert "dmui-status-badge--neutral" in html


def test_the_heading_comes_from_the_injected_page_title() -> None:
    html = _render([])
    assert ">Background jobs</h1>" in html
