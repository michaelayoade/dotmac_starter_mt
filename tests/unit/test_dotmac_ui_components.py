"""The component boundary: inert package data, host-supplied Jinja.

ADR-0006 § 2 assigns the Jinja/HTMX component library to `dotmac-ui`, and
`COMPATIBILITY.md` § "The component boundary" is the contract these tests hold
in place. Three failure modes are specifically worth catching, because each one
looks fine in this repo and breaks for a consumer:

1. **Templates present in the checkout but absent from the wheel.** Everything
   passes here and the installed package has no components at all.
2. **A component that needs a host filter or global.** It renders in the
   starter, whose environment has `local_datetime` and `brand`, and explodes on
   ERP, whose environment does not.
3. **A component styled with utility classes.** It renders unstyled anywhere the
   consumer's Tailwind content globs do not reach into site-packages — which is
   every correctly configured consumer, since none of them compile this package.
"""

from __future__ import annotations

import re
import subprocess
import sys
import zipfile
from pathlib import Path

import dotmac_ui
import pytest
from dotmac_ui.a11y import NON_TEXT_CONTRAST_MINIMUM, token_contrast
from dotmac_ui.components import COMPONENTS, ComponentContract
from jinja2 import Environment, FileSystemLoader, StrictUndefined

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_DIR = PROJECT_ROOT / "packages" / "dotmac-ui"


def _clean_environment() -> Environment:
    """A host with NOTHING installed on it — no globals, no filters.

    `StrictUndefined` so a component silently depending on a missing context
    variable raises here instead of rendering an empty string.
    """
    return Environment(
        loader=FileSystemLoader(str(dotmac_ui.template_dir())),
        autoescape=True,
        undefined=StrictUndefined,
    )


def _render(contract: ComponentContract, **kwargs: object) -> str:
    env = _clean_environment()
    template = env.get_template(contract.template)
    macro = getattr(template.module, contract.macro)
    return str(macro(**kwargs))


def _screen_samples() -> dict[str, dict[str, object]]:
    """Real arguments for the screen macros whose parameters are required."""
    from collections import defaultdict

    from dotmac_ui.entities import EntityLink, EntityRef
    from dotmac_ui.figures import FigureView
    from dotmac_ui.filters import ControlKind, FilterControl, FilterFormDefinition
    from dotmac_ui.lists import ListDefinition, ListFieldDefinition, PageMeta
    from dotmac_ui.navigation import NavEntry, Workspace, build_menu
    from dotmac_ui.previews import RecordPreview

    definition = ListDefinition(
        key="things",
        fields=(ListFieldDefinition("name", "Name", searchable=True, sortable=True),),
        default_sort="name",
    )
    query = definition.build_query(search=None, filters={})
    form = FilterFormDefinition(
        key="things",
        controls=(FilterControl("search", "Search", ControlKind.SEARCH),),
        list=definition,
    ).bind(base_url="/things", query=query)
    ref = EntityRef("thing", "t1", "Thing one")
    menu = build_menu(
        (Workspace("a", "A", "overview", 1),),
        {"x": "a"},
        (NavEntry("x", "X", "/x", 1),),
        "/x",
    )
    map_words = defaultdict(lambda: "word")
    return {
        "map_view": {
            "map_id": "m",
            "label": "Map",
            "words": map_words,
            "features": {"points": [], "lines": [], "areas": []},
        },
        "map_playback": {
            "map_id": "p",
            "label": "Day",
            "words": map_words,
            "units": [],
            "action": "/things",
        },
        "page_frame": {"title": "Title"},
        "workspace_menu": {"menu": menu},
        "filter_form": {"view": form},
        "data_table": {"columns": [{"key": "name", "label": "Name"}], "rows": ()},
        "pagination": {
            "meta": PageMeta.from_query(query, 0),
            "query": query,
            "base_url": "/things",
        },
        "entity_link": {"link": EntityLink("Thing", "/things/t1", "thing:t1")},
        "relation_panel": {"relations": ()},
        "quick_view_body": {
            "preview": RecordPreview(ref, None, ()),
            "href": "/things/t1",
            "links": {},
        },
        "text_field": {"name": "n", "label": "N"},
        "record_facts": {"facts": ({"label": "A", "text": "x"},)},
        "change_preview": {"facts": ({"label": "A", "text": "x"},)},
        "login_card": {"title": "T", "action": "/in", "csrf_token": "t"},
        "shell_frame": {"menu": menu, "search_url": "/search"},
        "value_list": {
            "rows": (),
            "tones": (),
            "words": {
                k: "w"
                for k in (
                    "heading",
                    "word",
                    "tone",
                    "order",
                    "enabled",
                    "meaning",
                    "required",
                    "move_up",
                    "move_down",
                )
            },
        },
        "bar_list": {"bars": (), "empty_title": "none"},
        "step_list": {
            "steps": ({"label": "A", "state": "current"},),
            "words": {"steps": "s", "done": "d", "current": "c", "upcoming": "u"},
        },
        "repeatable_rows": {
            "name": "r",
            "rows": (),
            "words": {
                k: "w"
                for k in (
                    "add",
                    "remove",
                    "move_up",
                    "move_down",
                    "row_added",
                    "row_removed",
                    "row_moved",
                )
            },
        },
        "match_names": {
            "name": "m",
            "rows": ({"name": "A", "choice": ""},),
            "options": (),
            "words": {"name": "w", "choice": "w", "blank": "w"},
        },
        "date_range": {
            "name_from": "a",
            "name_to": "b",
            "label": "L",
            "words": {"from": "f", "to": "t", "range_invalid": "x"},
        },
        "message_host": {
            "messages": (),
            "words": {"messages": "M", "dismiss": "D"},
        },
        "list_refresh": {
            "region_id": "r",
            "words": {"refreshing": "a", "refresh_failed": "b", "retry": "c"},
        },
        "list_empty": {
            "words": {
                "no_match_title": "a",
                "no_match_message": "b",
                "failed_title": "c",
                "failed_message": "d",
                "clear_filters": "e",
                "retry": "f",
            }
        },
        "action_bar": {
            "actions": (),
            "words": {},
            "csrf_token": "t",
            "subject": "S",
            "count_text": "1",
        },
        "figure_card": {"figure": FigureView("L", "1")},
        "settings_frame": {
            "groups": (),
            "search_url": "/s",
            "query": "",
            "filters": (),
            "words": dict.fromkeys(
                (
                    "search",
                    "search_submit",
                    "groups",
                    "filters",
                    "advanced",
                    "remove",
                    "narrow",
                ),
                "w",
            ),
        },
        "brand_mark": {"brand": {"name": "N"}},
        "preformatted_text": {"label": "L", "text": "t"},
        "preview_frame": {"title": "T", "document": "<p>x</p>"},
        "list_tabs": {"tabs": ()},
        "list_toolbar": {"view": form},
    }


@pytest.mark.parametrize("contract", COMPONENTS, ids=lambda c: c.macro)
def test_components_render_on_a_clean_host(contract: ComponentContract) -> None:
    """No custom filter, no global, no request — stock Jinja only."""
    rendered = _render(contract, **_screen_samples().get(contract.macro, {}))
    assert rendered.strip(), f"{contract.macro} rendered nothing"


@pytest.mark.parametrize("contract", COMPONENTS, ids=lambda c: c.macro)
def test_every_published_template_is_under_the_namespace(
    contract: ComponentContract,
) -> None:
    """A flat path would shadow a consumer's own `components/` in a ChoiceLoader."""
    assert contract.template.startswith(f"{dotmac_ui.TEMPLATE_NAMESPACE}/")
    assert (dotmac_ui.template_dir() / contract.template).is_file()


@pytest.mark.parametrize("contract", COMPONENTS, ids=lambda c: c.macro)
def test_component_markup_uses_only_published_classes(
    contract: ComponentContract,
) -> None:
    """No utility classes: a consumer never compiles this package's templates."""
    source = (dotmac_ui.template_dir() / contract.template).read_text(encoding="utf-8")
    used = {
        cls for attr in re.findall(r'class="([^"{}]*)"', source) for cls in attr.split()
    }
    assert used, f"{contract.macro} emits no classes at all — check the parser"
    unpublished = used - dotmac_ui.PUBLISHED_COMPONENT_CLASSES
    assert not unpublished, (
        f"{contract.macro} uses classes that are not published (utility classes "
        f"will not resolve for a consumer): {sorted(unpublished)}"
    )
    assert used <= contract.classes, (
        f"{contract.macro} emits classes its contract does not declare: "
        f"{sorted(used - contract.classes)}"
    )


@pytest.mark.parametrize("contract", COMPONENTS, ids=lambda c: c.macro)
def test_declared_parameters_match_the_macro_signature(
    contract: ComponentContract,
) -> None:
    """The parameter tuple is the published signature, so it cannot drift."""
    env = _clean_environment()
    macro = getattr(env.get_template(contract.template).module, contract.macro)
    assert tuple(macro.arguments) == contract.parameters


def test_empty_state_publishes_the_proven_product_signature() -> None:
    """ERP, Sub and CRM agree on this core even though their wrappers differ.

    The stable order lets ERP's cutover adapter map its positional legacy call
    once. Product-specific aliases, inferred illustrations and raw SVG are
    deliberately not part of the shared contract.
    """
    assert dotmac_ui.EMPTY_STATE.parameters == (
        "title",
        "message",
        "action_label",
        "action_url",
    )


def test_empty_state_preserves_the_product_call_shape() -> None:
    """Port the independently used logical core, after the product adapter."""
    env = _clean_environment()
    template = env.get_template(dotmac_ui.EMPTY_STATE.template)
    macro = getattr(template.module, dotmac_ui.EMPTY_STATE.macro)

    rendered = str(
        macro(
            "No Invoices",
            "Create one to begin billing this customer.",
            "New Invoice",
            "/finance/ar/invoices/new",
        )
    )

    assert 'class="dmui-empty-state__title"' in rendered
    assert "No Invoices" in rendered
    assert 'class="dmui-empty-state__message"' in rendered
    assert "Create one to begin billing this customer." in rendered
    assert 'href="/finance/ar/invoices/new"' in rendered
    assert "New Invoice" in rendered


def test_empty_state_icons_are_decorative_and_unfocusable() -> None:
    rendered = _render(
        dotmac_ui.EMPTY_STATE,
        title="No invoices",
        action_label="New invoice",
        action_url="/invoices/new",
    )
    assert rendered.count('aria-hidden="true"') == 2
    assert rendered.count('focusable="false"') == 2


def test_empty_state_visual_meets_non_text_contrast() -> None:
    for mode in ("light", "dark"):
        ratio = token_contrast("text-muted", "surface-secondary", mode)
        assert (
            ratio >= NON_TEXT_CONTRAST_MINIMUM
        ), f"empty-state visual contrast is {ratio:.2f}:1 in {mode} mode"


def test_published_classes_are_exactly_the_contracts_union() -> None:
    expected: set[str] = set()
    for contract in COMPONENTS:
        expected |= contract.classes
    assert dotmac_ui.PUBLISHED_COMPONENT_CLASSES == expected


def test_every_published_class_is_styled_by_the_compiled_stylesheet() -> None:
    """A declared class with no rule is a component that renders unstyled."""
    css = dotmac_ui.stylesheet_path().read_text(encoding="utf-8")
    defined = set(re.findall(r"\.([a-zA-Z_][\w-]*)", css))
    missing = dotmac_ui.PUBLISHED_COMPONENT_CLASSES - defined
    assert not missing, f"published but unstyled: {sorted(missing)}"


def test_component_css_resolves_entirely_through_tokens() -> None:
    """A component that hardcodes a colour cannot be re-themed by a consumer."""
    css = dotmac_ui.stylesheet_path().read_text(encoding="utf-8")
    start = css.index(".dmui-empty-state")
    block = css[start:]
    offenders = re.findall(r"#(?:[0-9a-fA-F]{3,8})\b|\brgba?\(|\bhsla?\(", block)
    assert not offenders, f"component CSS carries raw colour literals: {offenders}"


def test_the_optional_action_requires_both_label_and_url() -> None:
    without_action = _render(dotmac_ui.EMPTY_STATE, title="No parties found")
    label_only = _render(
        dotmac_ui.EMPTY_STATE,
        title="No parties found",
        action_label="New Party",
    )
    url_only = _render(
        dotmac_ui.EMPTY_STATE,
        title="No parties found",
        action_url="/admin/parties/create",
    )
    for rendered in (without_action, label_only, url_only):
        assert "dmui-empty-state__action" not in rendered

    with_action = _render(
        dotmac_ui.EMPTY_STATE,
        title="No parties found",
        action_label="New Party",
        action_url="/admin/parties/create",
    )
    assert 'href="/admin/parties/create"' in with_action
    assert "New Party" in with_action


def test_rendered_output_escapes_its_arguments() -> None:
    """Autoescaping is the host's setting, but the markup must not defeat it."""
    rendered = _render(
        dotmac_ui.EMPTY_STATE,
        title="<script>title()</script>",
        message="<script>message()</script>",
        action_label="<script>label()</script>",
        action_url='/?next=" onclick="alert(1)',
    )
    assert "<script>" not in rendered
    assert rendered.count("&lt;script&gt;") == 3
    assert "&#34; onclick=&#34;" in rendered


def _assert_empty_state_has_no_product_specific_seams(source: str) -> None:
    """The shared core cannot depend on one product's compatibility layer."""
    markup = re.sub(r"{#.*?#}", "", source, flags=re.DOTALL)
    forbidden = {
        "raw SVG input": r"\|\s*safe\b",
        "host icon helper": r"\bicon_path\s*\(",
        "host static path": r"[\"']/static/",
        "ERP compatibility alias": r"\b(?:cta_text|cta_href|action_text)\b",
        "English-title illustration inference": r"\billustration\b",
    }
    found = [name for name, pattern in forbidden.items() if re.search(pattern, markup)]
    assert not found, f"empty_state carries product-specific seams: {found}"


def test_empty_state_has_no_product_specific_seams() -> None:
    source = (dotmac_ui.template_dir() / dotmac_ui.EMPTY_STATE.template).read_text(
        encoding="utf-8"
    )
    _assert_empty_state_has_no_product_specific_seams(source)


def test_the_product_specific_seam_guard_still_bites() -> None:
    """Sensitivity proof: a raw caller-supplied SVG seam must fail closed."""
    with pytest.raises(AssertionError, match="raw SVG input"):
        _assert_empty_state_has_no_product_specific_seams("{{ icon | safe }}")


def test_map_frame_publishes_only_presentation_inputs() -> None:
    """The host owns map data, runtime, provider, viewport and domain policy."""
    assert dotmac_ui.MAP_FRAME.parameters == (
        "canvas_id",
        "label",
        "state",
        "status_title",
        "status_message",
    )


@pytest.mark.parametrize("state", ["ready", "loading", "empty", "error"])
def test_map_frame_renders_the_generic_view_state(state: str) -> None:
    rendered = _render(
        dotmac_ui.MAP_FRAME,
        canvas_id="operations-map",
        label="Operations map",
        state=state,
        status_title="Map status",
        status_message="The host supplied this message.",
    )

    assert 'id="operations-map"' in rendered
    assert 'aria-label="Operations map"' in rendered
    assert f"dmui-map-frame--{state}" in rendered
    assert f'aria-busy="{str(state == "loading").lower()}"' in rendered
    assert "Map status" in rendered
    assert "The host supplied this message." in rendered
    assert 'role="status"' in rendered
    assert 'aria-live="polite"' in rendered


def test_map_frame_does_not_invent_a_duplicate_canvas_id() -> None:
    rendered = _render(dotmac_ui.MAP_FRAME)

    assert 'class="dmui-map-frame__canvas"' in rendered
    assert 'id="' not in rendered
    assert 'aria-label="Map"' in rendered


def test_map_frame_fails_an_unknown_view_state_closed() -> None:
    rendered = _render(dotmac_ui.MAP_FRAME, state="tracking-technician")

    assert "dmui-map-frame--error" in rendered
    assert "tracking-technician" not in rendered


def _assert_map_frame_has_no_product_or_provider_policy(source: str) -> None:
    """A presentation primitive must not become a hidden map engine."""
    markup = re.sub(r"{#.*?#}", "", source, flags=re.DOTALL).lower()
    forbidden = {
        "map provider": r"\b(?:leaflet|mapbox|google maps|openstreetmap)\b",
        "remote or product asset": r"(?:https?://|[\"']/static/)",
        "network/data owner": r"\b(?:fetch|xmlhttprequest|websocket)\s*\(",
        "polling policy": r"\b(?:setinterval|settimeout)\s*\(",
        "location data shape": r"\b(?:latitude|longitude|latlng|geojson)\b",
        "product vocabulary": (
            r"\b(?:technician|vehicle|subscriber|work order|geofence|fleet)\b"
        ),
        "hard-coded coordinates": r"\[\s*-?\d{1,3}\.\d+\s*,\s*-?\d{1,3}\.\d+\s*\]",
        "inline sizing or palette": r"\bstyle\s*=",
    }
    found = [name for name, pattern in forbidden.items() if re.search(pattern, markup)]
    assert not found, f"map_frame carries product/provider policy: {found}"


def test_map_frame_has_no_product_or_provider_policy() -> None:
    source = (dotmac_ui.template_dir() / dotmac_ui.MAP_FRAME.template).read_text(
        encoding="utf-8"
    )
    _assert_map_frame_has_no_product_or_provider_policy(source)


def test_the_map_policy_guard_still_bites() -> None:
    """Sensitivity proof: a convenient provider default must fail the gate."""
    with pytest.raises(AssertionError, match="map provider"):
        _assert_map_frame_has_no_product_or_provider_policy(
            "<script>Leaflet.map('map')</script>"
        )


def test_map_frame_size_is_a_host_override_not_a_product_assumption() -> None:
    css = dotmac_ui.stylesheet_path().read_text(encoding="utf-8")

    size = dotmac_ui.token("map-frame-min-block-size")
    assert size.value == "24rem"
    assert "min-block-size: var(--dmui-map-frame-min-block-size);" in css
    assert "height: 500px" not in css
    assert "height: 66vh" not in css


@pytest.mark.parametrize(
    ("intent", "state"),
    [("info", "loading"), ("neutral", "empty"), ("negative", "error")],
)
def test_map_frame_state_panel_meets_text_contrast(intent: str, state: str) -> None:
    for mode in ("light", "dark"):
        ratio = token_contrast(
            f"status-{intent}-foreground",
            f"status-{intent}-surface",
            mode,
        )
        assert (
            ratio >= 4.5
        ), f"map-frame {state} text contrast is {ratio:.2f}:1 in {mode} mode"


def test_metric_card_is_clickable_only_when_the_host_supplies_a_route() -> None:
    linked = _render(
        dotmac_ui.METRIC_CARD,
        label="Customers",
        value="12,481",
        primary_detail="946 active",
        secondary_detail="10+ this month",
        href="/admin/customers",
        tone="positive",
    )
    assert linked.lstrip().startswith('<a class="dmui-metric-card')
    assert 'href="/admin/customers"' in linked
    assert "dmui-metric-card--link" in linked
    assert "946 active" in linked
    assert "10+ this month" in linked

    static = _render(dotmac_ui.METRIC_CARD, label="Alarms", value="11")
    assert static.lstrip().startswith('<article class="dmui-metric-card')
    assert "dmui-metric-card--static" in static
    assert "href=" not in static


def test_metric_card_fails_an_unknown_tone_closed() -> None:
    rendered = _render(dotmac_ui.METRIC_CARD, tone="urgent-customer")

    assert "dmui-metric-card--neutral" in rendered
    assert "urgent-customer" not in rendered


def test_notice_banner_exposes_an_accessible_dismiss_hook() -> None:
    rendered = _render(
        dotmac_ui.NOTICE_BANNER,
        title="What's new",
        message="Customer metrics have been refreshed.",
        dismiss_label="Dismiss what's new",
    )

    assert "data-dmui-dismissible" in rendered
    assert "data-dmui-dismiss" in rendered
    assert 'aria-label="Dismiss what&#39;s new"' in rendered
    assert "Customer metrics have been refreshed." in rendered


def test_ticket_chart_has_distinct_status_colours_and_a_service_team_select() -> None:
    series = (
        {
            "label": "Breached SLA",
            "tone": "negative",
            "path": "M44 180 L590 50",
        },
        {
            "label": "Near SLA",
            "tone": "warning",
            "path": "M44 190 L590 70",
        },
        {
            "label": "Newly created",
            "tone": "info",
            "path": "M44 200 L590 90",
        },
    )
    rendered = _render(
        dotmac_ui.DASHBOARD_LINE_CHART,
        title="Tickets Performance",
        description="SLA health by service team",
        series=series,
        range_label="17 Sep - 16 Oct",
        filter_label="Service team",
        filter_name="service_team",
        filter_options=(
            {"value": "all", "label": "All teams", "selected": True},
            {"value": "support", "label": "Support"},
        ),
    )

    assert 'name="service_team"' in rendered
    assert "data-dmui-chart-filter" in rendered
    assert "dmui-line-chart__series--negative" in rendered
    assert "dmui-line-chart__series--warning" in rendered
    assert "dmui-line-chart__series--info" in rendered
    assert "Breached SLA" in rendered
    assert "Near SLA" in rendered
    assert "Newly created" in rendered
    assert "Within SLA" not in rendered
    assert "customer" not in rendered.lower()


@pytest.mark.parametrize(
    "intent", ["neutral", "positive", "info", "warning", "negative"]
)
def test_chart_series_meet_non_text_contrast(intent: str) -> None:
    for mode in ("light", "dark"):
        ratio = token_contrast(f"status-{intent}-foreground", "surface-secondary", mode)
        assert (
            ratio >= NON_TEXT_CONTRAST_MINIMUM
        ), f"chart {intent} series contrast is {ratio:.2f}:1 in {mode} mode"


def test_notification_toast_has_accessible_eight_second_hook() -> None:
    rendered = _render(
        dotmac_ui.NOTIFICATION_TOAST,
        title="You were mentioned",
        message="A service team mentioned you on ticket #1842.",
        action_label="Open ticket",
        action_url="/admin/tickets/1842",
    )

    assert 'role="status"' in rendered
    assert 'aria-live="polite"' in rendered
    assert 'aria-atomic="true"' in rendered
    assert 'data-dmui-auto-dismiss-ms="8000"' in rendered
    assert 'href="/admin/tickets/1842"' in rendered
    assert "data-dmui-dismiss" in rendered


def test_dashboard_panel_span_is_host_controlled_and_fails_closed() -> None:
    full = _render(dotmac_ui.DASHBOARD_PANEL, title="Important activity", span="full")
    invalid = _render(
        dotmac_ui.DASHBOARD_PANEL, title="Important activity", span="wide"
    )

    assert "dmui-dashboard-panel--full" in full
    assert "dmui-dashboard-panel--half" in invalid
    assert "wide" not in invalid


@pytest.mark.slow
def test_the_templates_are_present_in_the_built_wheel(tmp_path: Path) -> None:
    """Package data that is not packaged is a source-checkout-only feature.

    Builds the real wheel rather than inspecting `pyproject.toml`, because the
    thing that breaks a consumer is the archive's contents, not the intent
    expressed in the include list.
    """
    result = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-m",
            "poetry",
            "build",
            "--format",
            "wheel",
            "--output",
            str(tmp_path),
        ],
        cwd=PACKAGE_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        pytest.skip(f"poetry build unavailable: {result.stderr.strip()[:200]}")

    wheels = list(tmp_path.glob("*.whl"))
    assert wheels, "poetry build produced no wheel"
    with zipfile.ZipFile(wheels[0]) as archive:
        names = set(archive.namelist())

    for contract in COMPONENTS:
        expected = f"dotmac_ui/templates/{contract.template}"
        assert expected in names, (
            f"{expected} is missing from the wheel; the consumer would install a "
            f"package with no components. Wheel contains: {sorted(names)[:20]}"
        )


def test_status_badge_renders_label_and_tone() -> None:
    rendered = _render(dotmac_ui.STATUS_BADGE, label="Succeeded", tone="positive")
    assert "dmui-status-badge--positive" in rendered
    assert "Succeeded" in rendered


def test_status_badge_unknown_tone_renders_neutral() -> None:
    rendered = _render(dotmac_ui.STATUS_BADGE, label="Odd", tone="bogus")
    assert "dmui-status-badge--neutral" in rendered
    assert "bogus" not in rendered


def test_status_badge_escapes_the_label() -> None:
    rendered = _render(dotmac_ui.STATUS_BADGE, label="<b>x</b>", tone="info")
    assert "<b>" not in rendered
    assert "&lt;b&gt;" in rendered


def test_status_badge_names_no_tone_and_is_not_a_live_region() -> None:
    """The visible label is the accessible name; a tone is never spoken."""
    rendered = _render(dotmac_ui.STATUS_BADGE, label="Failed", tone="negative")
    assert "aria-label" not in rendered
    assert "role=" not in rendered
    assert 'aria-hidden="true"' in rendered  # the decorative indicator only


def test_status_badge_template_names_no_product() -> None:
    source = (dotmac_ui.template_dir() / dotmac_ui.STATUS_BADGE.template).read_text(
        encoding="utf-8"
    )
    for noun in ("invoice", "subscriber", "ticket", "payment", "customer"):
        assert noun not in source.lower()
