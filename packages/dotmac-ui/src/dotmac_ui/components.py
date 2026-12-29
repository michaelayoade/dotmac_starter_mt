"""The Jinja/HTMX component library — package data, not a runtime dependency.

ADR-0006 § 2 assigns the component library to this package. Shipping Jinja
templates from a **dependency-free** package works because the templates are
INERT DATA: this module resolves a directory, and the HOST supplies Jinja. There
is no `import jinja2` here, in this package, or in its dependency set — the
consumer already has an environment, and hands it one more search path.

A consumer wires it exactly like the stylesheet, through an anonymous slot::

    spec = ProductAssemblySpec(
        packaged_template_dirs=(dotmac_ui.template_dir(),),
        packaged_static_dirs=(dotmac_ui.static_dir(),),
        stylesheets=(dotmac_ui.stylesheet_url(),),
    )

and then, in any template::

    {% from "dotmac_ui/components/empty_state.html" import empty_state %}
    {{ empty_state(title="No parties found") }}

## Why the namespaced path

`template_dir()` points at a directory whose ONLY child is `dotmac_ui/`, so
every template this package publishes is addressed as
`dotmac_ui/components/<name>.html`. A flat `components/empty_state.html` would
collide with the kernel's own `components/` tree the moment both are in one
`ChoiceLoader`, and the winner would depend on layer order — a silent,
order-dependent override of one package's markup by another's. The namespace
makes that impossible rather than unlikely.

## What a component may assume

Nothing beyond stock Jinja. A published template uses no custom filter, no
global, no context processor, and no `url_for` — every value it renders arrives
as a macro argument. That is what `test_components_render_on_a_clean_host`
proves, with a bare `Environment` that has none of the kernel's globals
installed. HTMX and Alpine are likewise not assumed: the markup is static, and a
consumer adds `hx-*` attributes from the outside if it wants them.

Styling is `.dmui-*` classes defined in the compiled stylesheet, never utility
classes. A consumer does not compile this package's templates, so a template
carrying `bg-slate-700` would render unstyled anywhere the consumer's Tailwind
content globs do not reach into site-packages — which is every correctly
configured consumer.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Final

_PKG_DIR: Final[Path] = Path(__file__).resolve().parent
_TEMPLATE_DIR: Final[Path] = _PKG_DIR / "templates"

#: The single top-level directory inside `template_dir()`. Every published
#: template lives under it, so a host's loader cannot confuse a dotmac-ui
#: template with one of its own.
TEMPLATE_NAMESPACE: Final[str] = "dotmac_ui"


@dataclass(frozen=True, slots=True)
class ComponentContract:
    """One published component: where it lives, how it is called, what it styles.

    The parameter tuple is the SIGNATURE, and it is part of the published
    contract: removing a parameter or changing what one means is a breaking
    change to the UI contract version, exactly like removing a token.
    """

    #: Loader-relative template path, always under `TEMPLATE_NAMESPACE`.
    template: str
    #: The macro to import from that template.
    macro: str
    #: Accepted macro parameters, in positional order.
    parameters: tuple[str, ...]
    #: Every `.dmui-*` class the macro's markup emits.
    classes: frozenset[str]
    #: Further public macros in the same template whose classes are part of
    #: `classes` (the release proof renders them too).
    extra_macros: tuple[str, ...] = ()


EMPTY_STATE: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/empty_state.html",
    macro="empty_state",
    parameters=("title", "message", "action_label", "action_url"),
    classes=frozenset(
        {
            "dmui-empty-state",
            "dmui-empty-state__visual",
            "dmui-empty-state__icon",
            "dmui-empty-state__title",
            "dmui-empty-state__message",
            "dmui-empty-state__action",
            "dmui-empty-state__action-icon",
        }
    ),
)

MAP_FRAME: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/map_frame.html",
    macro="map_frame",
    parameters=(
        "canvas_id",
        "label",
        "state",
        "status_title",
        "status_message",
    ),
    classes=frozenset(
        {
            "dmui-map-frame",
            "dmui-map-frame--ready",
            "dmui-map-frame--loading",
            "dmui-map-frame--empty",
            "dmui-map-frame--error",
            "dmui-map-frame__canvas",
            "dmui-map-frame__state",
            "dmui-map-frame__state-panel",
            "dmui-map-frame__state-indicator",
            "dmui-map-frame__state-title",
            "dmui-map-frame__state-message",
            "dmui-map-frame__live",
        }
    ),
)

DASHBOARD_GRID: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/dashboard_grid.html",
    macro="dashboard_grid",
    parameters=("label",),
    classes=frozenset({"dmui-dashboard-grid"}),
)

DASHBOARD_PANEL: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/dashboard_panel.html",
    macro="dashboard_panel",
    parameters=("title", "description", "action_label", "action_url", "span"),
    classes=frozenset(
        {
            "dmui-dashboard-panel",
            "dmui-dashboard-panel--half",
            "dmui-dashboard-panel--full",
            "dmui-dashboard-panel__header",
            "dmui-dashboard-panel__heading",
            "dmui-dashboard-panel__title",
            "dmui-dashboard-panel__description",
            "dmui-dashboard-panel__action",
            "dmui-dashboard-panel__body",
        }
    ),
)

METRIC_CARD: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/metric_card.html",
    macro="metric_card",
    parameters=(
        "label",
        "value",
        "primary_detail",
        "secondary_detail",
        "href",
        "tone",
    ),
    classes=frozenset(
        {
            "dmui-metric-card",
            "dmui-metric-card--link",
            "dmui-metric-card--static",
            "dmui-metric-card--neutral",
            "dmui-metric-card--positive",
            "dmui-metric-card--info",
            "dmui-metric-card--warning",
            "dmui-metric-card--negative",
            "dmui-metric-card__heading",
            "dmui-metric-card__label",
            "dmui-metric-card__value",
            "dmui-metric-card__details",
            "dmui-metric-card__primary-detail",
            "dmui-metric-card__secondary-detail",
        }
    ),
)

NOTICE_BANNER: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/notice_banner.html",
    macro="notice_banner",
    parameters=("title", "message", "dismiss_label"),
    classes=frozenset(
        {
            "dmui-notice-banner",
            "dmui-notice-banner__content",
            "dmui-notice-banner__indicator",
            "dmui-notice-banner__title",
            "dmui-notice-banner__message",
            "dmui-notice-banner__dismiss",
        }
    ),
)

DASHBOARD_LINE_CHART: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/dashboard_line_chart.html",
    macro="dashboard_line_chart",
    parameters=(
        "title",
        "description",
        "series",
        "range_label",
        "filter_label",
        "filter_name",
        "filter_options",
    ),
    classes=frozenset(
        {
            "dmui-line-chart",
            "dmui-line-chart__header",
            "dmui-line-chart__heading",
            "dmui-line-chart__title",
            "dmui-line-chart__description",
            "dmui-line-chart__toolbar",
            "dmui-line-chart__filter",
            "dmui-line-chart__filter-label",
            "dmui-line-chart__select",
            "dmui-line-chart__range",
            "dmui-line-chart__legend",
            "dmui-line-chart__legend-item",
            "dmui-line-chart__swatch",
            "dmui-line-chart__swatch--neutral",
            "dmui-line-chart__swatch--positive",
            "dmui-line-chart__swatch--info",
            "dmui-line-chart__swatch--warning",
            "dmui-line-chart__swatch--negative",
            "dmui-line-chart__figure",
            "dmui-line-chart__svg",
            "dmui-line-chart__grid",
            "dmui-line-chart__series",
            "dmui-line-chart__series--neutral",
            "dmui-line-chart__series--positive",
            "dmui-line-chart__series--info",
            "dmui-line-chart__series--warning",
            "dmui-line-chart__series--negative",
        }
    ),
)

NOTIFICATION_TOAST: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/notification_toast.html",
    macro="notification_toast",
    parameters=(
        "title",
        "message",
        "action_label",
        "action_url",
        "dismiss_label",
        "auto_dismiss_ms",
    ),
    classes=frozenset(
        {
            "dmui-notification-toast",
            "dmui-notification-toast__content",
            "dmui-notification-toast__title",
            "dmui-notification-toast__message",
            "dmui-notification-toast__actions",
            "dmui-notification-toast__action",
            "dmui-notification-toast__dismiss",
        }
    ),
)

STATUS_BADGE: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/status_badge.html",
    macro="status_badge",
    parameters=("label", "tone"),
    classes=frozenset(
        {
            "dmui-status-badge",
            "dmui-status-badge--neutral",
            "dmui-status-badge--positive",
            "dmui-status-badge--info",
            "dmui-status-badge--warning",
            "dmui-status-badge--negative",
            "dmui-status-badge__indicator",
            "dmui-status-badge__label",
        }
    ),
)

# -- shared screen parts (staff screens) ------------------------------------

PAGE_FRAME: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/page_frame.html",
    macro="page_frame",
    parameters=(
        "title",
        "back_href",
        "back_label",
        "actions",
        "badges",
        "count",
        "more",
        "more_label",
        "quiet_title",
    ),
    classes=frozenset(
        {
            "dmui-button",
            "dmui-button--primary",
            "dmui-action",
            "dmui-action--negative",
            "dmui-action--warning",
            "dmui-more",
            "dmui-more__menu",
            "dmui-more__item",
            "dmui-more__item--negative",
            "dmui-page-frame",
            "dmui-page-frame__badges",
            "dmui-page-frame__count",
            "dmui-page-frame__actions",
            "dmui-page-frame__back",
            "dmui-page-frame__body",
            "dmui-page-frame__header",
            "dmui-page-frame__title",
            "dmui-page-frame__title--quiet",
        }
    )
    | STATUS_BADGE.classes,
)

WORKSPACE_MENU: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/workspace_menu.html",
    macro="workspace_menu",
    parameters=("menu", "search_url"),
    classes=frozenset(
        {
            "dmui-workspace-menu",
            "dmui-workspace-menu__chevron",
            "dmui-workspace-menu__entries",
            "dmui-workspace-menu__entry",
            "dmui-workspace-menu__entry--beneath",
            "dmui-workspace-menu__entry--active",
            "dmui-workspace-menu__group",
            "dmui-workspace-menu__group--active",
            "dmui-workspace-menu__groups",
            "dmui-workspace-menu__icon",
            "dmui-workspace-menu__label",
            "dmui-workspace-menu__result",
            "dmui-workspace-menu__results",
            "dmui-workspace-menu__row",
            "dmui-workspace-menu__toggle",
            "dmui-workspace-menu__trigger",
            "dmui-workspace-menu__trigger--active",
        }
    ),
)

FILTER_FORM: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/filter_form.html",
    macro="filter_form",
    parameters=("view", "direction_labels"),
    classes=frozenset(
        {
            "dmui-entity-link",
            "dmui-button",
            "dmui-button--primary",
            "dmui-filter-form",
            "dmui-filter-form__actions",
            "dmui-filter-form__box",
            "dmui-filter-form__check",
            "dmui-filter-form__chip",
            "dmui-filter-form__chip-remove",
            "dmui-filter-form__chips",
            "dmui-filter-form__control",
            "dmui-filter-form__field",
            "dmui-filter-form__field--query",
            "dmui-filter-form__form",
            "dmui-filter-form__label",
            "dmui-filter-form__more",
            "dmui-filter-form__row",
            "dmui-filter-form__summary",
        }
    ),
)

DATA_TABLE: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/data_table.html",
    macro="data_table",
    extra_macros=("data_cell", "selection_banner"),
    parameters=(
        "columns",
        "rows",
        "query",
        "base_url",
        "label",
        "empty_title",
        "row_ids",
        "selection",
        "layout",
        "words",
        "failed",
        "filtered",
        "empty_message",
        "create_label",
        "create_url",
        "clear_url",
        "retry_url",
    ),
    classes=frozenset(
        {
            "dmui-table",
            "dmui-table-wrap",
            "dmui-table__cell--end",
            "dmui-table__cell",
            "dmui-table__cell--nowrap",
            "dmui-table__cell--title",
            "dmui-table__head",
            "dmui-table__heading",
            "dmui-table__row",
            "dmui-table__sort",
            "dmui-button",
            "dmui-list-empty",
            "dmui-list-empty--empty",
            "dmui-list-empty--no_match",
            "dmui-list-empty__actions",
            "dmui-list-empty__mark",
            "dmui-list-empty__message",
            "dmui-list-empty__title",
            "dmui-table__empty-row",
            "dmui-table__sort--active",
            "dmui-table__mark",
            "dmui-table__select",
            "dmui-table__box",
            "dmui-table-wrap--cards",
            "dmui-table-wrap--rows",
            "dmui-selection-banner",
            "dmui-selection-banner__link",
        }
    ),
)

PAGINATION: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/pagination.html",
    macro="pagination",
    parameters=("meta", "query", "base_url", "sizes", "words"),
    classes=frozenset(
        {
            "dmui-pagination",
            "dmui-pagination__sizes",
            "dmui-pagination__sizes-label",
            "dmui-pagination__gap",
            "dmui-pagination__page",
            "dmui-pagination__page--current",
            "dmui-pagination__page--disabled",
            "dmui-pagination__pages",
            "dmui-pagination__summary",
        }
    ),
)

ENTITY_LINK: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/entity_link.html",
    macro="entity_link",
    extra_macros=("record_link",),
    parameters=("link",),
    classes=frozenset(
        {
            "dmui-entity-link",
            "dmui-entity-link--plain",
        }
    ),
)

RELATION_PANEL: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/relation_panel.html",
    macro="relation_panel",
    parameters=("relations",),
    classes=frozenset(
        {
            "dmui-relations",
            "dmui-relations__count",
            "dmui-relations__label",
            "dmui-relations__record",
            "dmui-relations__row",
        }
    )
    | ENTITY_LINK.classes,
)

QUICK_VIEW: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/quick_view.html",
    macro="quick_view_body",
    extra_macros=("quick_view_dialog",),
    parameters=("preview", "href", "links", "actions"),
    classes=frozenset(
        {
            "dmui-button",
            "dmui-button--primary",
            "dmui-quick-view",
            "dmui-quick-view__body",
            "dmui-quick-view__fact",
            "dmui-quick-view__facts",
            "dmui-quick-view__actions",
            "dmui-quick-view__header",
            "dmui-quick-view__open",
            "dmui-quick-view__open-icon",
            "dmui-quick-view__open-text",
            "dmui-quick-view__status",
            "dmui-quick-view__term",
            "dmui-quick-view__title",
            "dmui-quick-view__value",
        }
    )
    | STATUS_BADGE.classes
    | RELATION_PANEL.classes,
)

FORM_FIELDS: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/form_fields.html",
    macro="text_field",
    extra_macros=(
        "field_message",
        "shown_when",
        "disclosure",
        "csrf_field",
        "textarea_field",
        "select_field",
        "checkbox_field",
        "lookup_field",
        "file_attributes",
        "file_field",
        "form_actions",
    ),
    parameters=(
        "name",
        "label",
        "value",
        "error",
        "required",
        "kind",
        "autocomplete",
        "placeholder",
        "live",
    ),
    classes=frozenset(
        {
            "dmui-field-notes",
            "dmui-field-notes__hint",
            "dmui-form",
            "dmui-button",
            "dmui-button--primary",
            "dmui-field",
            "dmui-field--check",
            "dmui-field__box",
            "dmui-field__check",
            "dmui-field__control",
            "dmui-field__error",
            "dmui-field__label",
            "dmui-shown-when",
            "dmui-disclosure",
            "dmui-disclosure__body",
            "dmui-disclosure__note",
            "dmui-disclosure__title",
            "dmui-form-actions",
            "dmui-form-actions__secondary",
            "dmui-form-actions--sticky",
            "dmui-action",
            "dmui-action--info",
            "dmui-action--negative",
            "dmui-action--neutral",
            "dmui-action--positive",
            "dmui-action--warning",
        }
    ),
)

SHELL_PARTS: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/shell_parts.html",
    macro="shell_frame",
    extra_macros=(
        "search_group",
        "workspace_home",
        "workspace_home_group",
        "shell_icon",
    ),
    parameters=(
        "menu",
        "search_url",
        "query",
        "search_label",
        "sign_out_url",
        "csrf_token",
        "skip_label",
        "menu_label",
        "rail_label",
        "sign_out_label",
        "brand_name",
        "user_name",
        "brand",
        "messages",
        "message_words",
        "leave_ms",
        "sign_out_link",
    ),
    classes=frozenset(
        {
            "dmui-button",
            "dmui-brand-mark",
            "dmui-brand-mark__logo",
            "dmui-brand-mark__logo--dark",
            "dmui-brand-mark__logo--light",
            "dmui-brand-mark__name",
            "dmui-brand-mark--shell",
            "dmui-brand-mark--signin",
            "dmui-search-group",
            "dmui-shell",
            "dmui-shell__brand",
            "dmui-shell__brandbar",
            "dmui-shell__icon",
            "dmui-shell__trail",
            "dmui-shell__trail-list",
            "dmui-shell__user",
            "dmui-shell__user-name",
            "dmui-shell__user-summary",
            "dmui-workspace-home",
            "dmui-shell__body",
            "dmui-shell__drawer",
            "dmui-shell__main",
            "dmui-shell__rail",
            "dmui-shell__search",
            "dmui-shell__search--global",
            "dmui-shell__sidebar",
            "dmui-shell__signout",
            "dmui-shell__skip",
            "dmui-shell__topbar",
            "dmui-workspace-home__group",
        }
    )
    | WORKSPACE_MENU.classes,
)

RECORD_LAYOUT: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/record_layout.html",
    macro="record_facts",
    extra_macros=(
        "record_panel",
        "record_actions",
        "record_note",
        "record_entry",
        "record_history",
        "record_relation",
    ),
    parameters=("facts", "links", "wide"),
    classes=frozenset(
        {
            "dmui-button",
            "dmui-button--primary",
            "dmui-panel",
            "dmui-panel__body",
            "dmui-panel__title",
            "dmui-panel__head",
            "dmui-panel__tools",
            "dmui-table-wrap",
            "dmui-record-actions",
            "dmui-record-facts--wide",
            "dmui-record-history",
            "dmui-record-history__row",
            "dmui-record-history__what",
            "dmui-record-history__when",
            "dmui-record-history__who",
            "dmui-record-relation",
            "dmui-record-entry",
            "dmui-record-entry__body",
            "dmui-record-entry__head",
            "dmui-record-entry__when",
            "dmui-record-entry__who",
            "dmui-record-facts",
            "dmui-record-facts__row",
            "dmui-record-facts__row--full",
            "dmui-record-facts__term",
            "dmui-record-facts__value",
            "dmui-record-note",
        }
    )
    | STATUS_BADGE.classes
    | ENTITY_LINK.classes,
)

LOGIN_CARD: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/login_card.html",
    macro="login_card",
    parameters=(
        "title",
        "action",
        "csrf_token",
        "next_url",
        "error",
        "email_label",
        "password_label",
        "submit_label",
        "brand",
    ),
    classes=frozenset(
        {
            "dmui-brand-mark--signin",
            "dmui-brand-mark",
            "dmui-brand-mark__logo",
            "dmui-brand-mark__logo--dark",
            "dmui-brand-mark__logo--light",
            "dmui-brand-mark__name",
            "dmui-login",
            "dmui-login__button",
            "dmui-login__card",
            "dmui-login__error",
            "dmui-login__form",
            "dmui-login__input",
            "dmui-login__label",
            "dmui-login__title",
        }
    ),
)

#: Every component this contract version publishes.
LIST_TABS: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/list_tabs.html",
    macro="list_tabs",
    parameters=("tabs", "label", "words"),
    classes=frozenset(
        {
            "dmui-button",
            "dmui-more",
            "dmui-more__item",
            "dmui-more__menu",
            "dmui-tabs",
            "dmui-tabs__count",
            "dmui-tabs-row",
            "dmui-tabs__tab",
            "dmui-tabs__tab--active",
        }
    ),
)
LIST_TOOLBAR: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/list_toolbar.html",
    macro="list_toolbar",
    extra_macros=("columns_panel", "view_switch"),
    parameters=("view", "columns", "switch", "words", "live_ms"),
    classes=frozenset(
        {
            "dmui-list-part",
            "dmui-button",
            "dmui-button--primary",
            "dmui-columns",
            "dmui-columns__box",
            "dmui-columns__item",
            "dmui-columns__label",
            "dmui-columns__list",
            "dmui-columns__move",
            "dmui-columns__step",
            "dmui-filter-form__box",
            "dmui-filter-form__check",
            "dmui-filter-form__control",
            "dmui-filter-form__field",
            "dmui-filter-form__label",
            "dmui-form-actions",
            "dmui-toolbar",
            "dmui-toolbar__chips",
            "dmui-toolbar__clear",
            "dmui-toolbar__count",
            "dmui-toolbar__field",
            "dmui-toolbar__filters",
            "dmui-toolbar__form",
            "dmui-toolbar__label",
            "dmui-toolbar__line",
            "dmui-toolbar__panel",
            "dmui-toolbar__reset",
            "dmui-toolbar__search",
            "dmui-toolbar__sheet",
            "dmui-toolbar__trigger",
            "dmui-view-switch",
            "dmui-view-switch__item",
            "dmui-view-switch__item--current",
            "dmui-view-switch__item--narrow-current",
            "dmui-view-switch__item--wide-current",
        }
    )
    | FILTER_FORM.classes,
)

ACTION_PARTS: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/actions.html",
    macro="action_bar",
    extra_macros=(
        "row_menu",
        "confirm_dialog",
        "bulk_bar",
        "action_section",
        "result_list",
    ),
    parameters=(
        "actions",
        "words",
        "csrf_token",
        "subject",
        "count_text",
        "record_ids",
        "scope",
        "target_text",
    ),
    classes=frozenset(
        {
            "dmui-action",
            "dmui-action--info",
            "dmui-action--negative",
            "dmui-action--neutral",
            "dmui-action--positive",
            "dmui-action--warning",
            "dmui-action-bar",
            "dmui-action__form",
            "dmui-action-section",
            "dmui-action-section__body",
            "dmui-action-section__title",
            "dmui-bulk-bar",
            "dmui-bulk-bar__actions",
            "dmui-bulk-bar__count",
            "dmui-button",
            "dmui-confirm",
            "dmui-confirm--page",
            "dmui-confirm__count",
            "dmui-confirm__effect",
            "dmui-confirm__fields",
            "dmui-confirm__footer",
            "dmui-confirm__form",
            "dmui-confirm__subject",
            "dmui-confirm__title",
            "dmui-entity-link",
            "dmui-field",
            "dmui-field__control",
            "dmui-field__label",
            "dmui-result-list",
            "dmui-result-list__item",
            "dmui-result-list__items",
            "dmui-result-list__label",
            "dmui-result-list__reason",
            "dmui-result-list__summary",
            "dmui-row-menu",
            "dmui-row-menu__dots",
            "dmui-row-menu__item",
            "dmui-row-menu__list",
            "dmui-row-menu__summary",
        }
    )
    | STATUS_BADGE.classes,
)


FIGURES: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/figures.html",
    macro="figure_card",
    extra_macros=(
        "figure_section",
        "figure_home",
        "figure_levels",
        "section_card",
        "layout_grid",
    ),
    parameters=("figure", "words"),
    classes=frozenset(
        {
            "dmui-figure",
            "dmui-figure--live",
            "dmui-figure--period",
            "dmui-figure--unavailable",
            "dmui-figure--zero",
            "dmui-figure__label",
            "dmui-figure__link",
            "dmui-figure__note",
            "dmui-figure__retry",
            "dmui-figure__state",
            "dmui-figure__value",
            "dmui-figure-home",
            "dmui-level",
            "dmui-level--compact",
            "dmui-level--normal",
            "dmui-level--strong",
            "dmui-level__fill",
            "dmui-level__grid",
            "dmui-level__heading",
            "dmui-levels",
            "dmui-layout-grid",
            "dmui-layout-grid--aside",
            "dmui-layout-grid--form",
            "dmui-layout-grid--large",
            "dmui-layout-grid--small",
            "dmui-section-card",
            "dmui-section-card__body",
            "dmui-section-card__heading",
            "dmui-section-card__heading-link",
            "dmui-section-card__link",
        }
    )
    | EMPTY_STATE.classes,
)

SETTINGS_FRAME: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/settings_parts.html",
    macro="settings_frame",
    extra_macros=(
        "settings_advanced",
        "field_notes",
        "color_field",
        "image_field",
        "choice_field",
        "settings_item",
        "switch_field",
    ),
    parameters=("groups", "search_url", "query", "filters", "words", "current"),
    classes=frozenset(
        {
            "dmui-button",
            "dmui-choice-field",
            "dmui-choice-field__filter",
            "dmui-color-field",
            "dmui-color-field__picker",
            "dmui-color-field__row",
            "dmui-color-field__text",
            "dmui-entity-link",
            "dmui-field",
            "dmui-field-notes",
            "dmui-field-notes__hint",
            "dmui-field-notes__off",
            "dmui-field__box",
            "dmui-field__check",
            "dmui-field__control",
            "dmui-field__error",
            "dmui-field__label",
            "dmui-image-field",
            "dmui-image-field__current",
            "dmui-image-field__current--dark",
            "dmui-image-field__input",
            "dmui-image-field__name",
            "dmui-image-field__row",
            "dmui-image-field__image",
            "dmui-settings",
            "dmui-settings-advanced",
            "dmui-settings-advanced__body",
            "dmui-settings-advanced__title",
            "dmui-settings__body",
            "dmui-settings__current",
            "dmui-settings__item",
            "dmui-settings__item--wide",
            "dmui-switch-field",
            "dmui-settings__filter",
            "dmui-settings__filter--active",
            "dmui-settings__filter-count",
            "dmui-settings__filters",
            "dmui-settings__group",
            "dmui-settings__group-title",
            "dmui-settings__groups",
            "dmui-settings__jump",
            "dmui-settings__jump-title",
            "dmui-settings__main",
            "dmui-settings__page",
            "dmui-settings__page--active",
            "dmui-settings__pages",
            "dmui-settings__search",
            "dmui-settings__side",
        }
    )
    | STATUS_BADGE.classes
    | ENTITY_LINK.classes,
)

BRAND_MARK: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/brand_mark.html",
    macro="brand_mark",
    parameters=("brand", "place", "min_height"),
    classes=frozenset(
        {
            "dmui-brand-mark",
            "dmui-brand-mark--shell",
            "dmui-brand-mark--signin",
            "dmui-brand-mark__logo",
            "dmui-brand-mark__logo--dark",
            "dmui-brand-mark__logo--light",
            "dmui-brand-mark__name",
        }
    ),
)


LIST_EMPTY: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/list_empty.html",
    macro="list_empty",
    extra_macros=("list_empty_row",),
    parameters=(
        "words",
        "failed",
        "filtered",
        "empty_title",
        "empty_message",
        "create_label",
        "create_url",
        "clear_url",
        "retry_url",
    ),
    classes=frozenset(
        {
            "dmui-button",
            "dmui-button--primary",
            "dmui-list-empty",
            "dmui-list-empty--empty",
            "dmui-list-empty--failed",
            "dmui-list-empty--no_match",
            "dmui-list-empty__actions",
            "dmui-list-empty__message",
            "dmui-list-empty__mark",
            "dmui-list-empty__title",
            "dmui-table__empty-row",
        }
    ),
)

MESSAGE_HOST: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/message_host.html",
    macro="message_host",
    parameters=("messages", "words", "leave_ms"),
    classes=frozenset(
        {
            "dmui-message",
            "dmui-message--info",
            "dmui-message--negative",
            "dmui-message--positive",
            "dmui-message--warning",
            "dmui-message__dismiss",
            "dmui-message__text",
            "dmui-messages",
        }
    ),
)

LIST_REFRESH: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/list_refresh.html",
    macro="list_refresh",
    extra_macros=("list_part",),
    parameters=("region_id", "words", "delay_ms", "retry_url"),
    classes=frozenset(
        {
            "dmui-button",
            "dmui-list-refresh",
            "dmui-list-refresh__announce",
            "dmui-list-refresh__busy",
            "dmui-list-refresh__failed",
            "dmui-list-refresh__spinner",
            "dmui-list-refresh__status",
            "dmui-list-part",
        }
    ),
)

_FIELD_CLASSES: Final[frozenset[str]] = frozenset(
    {
        "dmui-field",
        "dmui-field__control",
        "dmui-field__error",
        "dmui-field__label",
    }
)
CHANGE_PREVIEW: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/change_preview.html",
    macro="change_preview",
    extra_macros=("edit_beside",),
    parameters=("facts",),
    classes=frozenset(
        {
            "dmui-change-preview",
            "dmui-change-preview__row",
            "dmui-change-preview__row--new",
            "dmui-change-preview__term",
            "dmui-change-preview__value",
            "dmui-edit-beside",
            "dmui-edit-beside__fields",
            "dmui-edit-beside__inner",
            "dmui-edit-beside__preview",
        }
    ),
)

BAR_LIST: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/bar_list.html",
    macro="bar_list",
    parameters=("bars", "empty_title"),
    classes=frozenset(
        {
            "dmui-bar",
            "dmui-bar--negative",
            "dmui-bar__label",
            "dmui-bar__track",
            "dmui-bar__value",
            "dmui-bars",
        }
    ),
)

STEP_LIST: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/step_list.html",
    macro="step_list",
    parameters=("steps", "words"),
    classes=frozenset(
        {
            "dmui-step",
            "dmui-step--current",
            "dmui-step--done",
            "dmui-step--upcoming",
            "dmui-step__label",
            "dmui-step__link",
            "dmui-step__number",
            "dmui-step__state",
            "dmui-steps",
        }
    ),
)
REPEATABLE_ROWS: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/repeatable_rows.html",
    macro="repeatable_rows",
    parameters=(
        "name",
        "rows",
        "words",
        "min_rows",
        "max_rows",
        "blank_rows",
        "numbered",
    ),
    classes=frozenset(
        {
            "dmui-button",
            "dmui-repeat",
            "dmui-repeat--numbered",
            "dmui-repeat__controls",
            "dmui-repeat__fields",
            "dmui-repeat__row",
            "dmui-repeat__rows",
            "dmui-repeat__status",
        }
    ),
)
MATCH_NAMES: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/match_names.html",
    macro="match_names",
    parameters=("name", "rows", "options", "words", "editable", "blank_rows"),
    classes=frozenset({"dmui-match", "dmui-match__name", "dmui-match__pair"}),
)
FILTER_ADVANCED: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/filter_advanced.html",
    macro="date_range",
    extra_macros=("condition_rows",),
    parameters=(
        "name_from",
        "name_to",
        "label",
        "words",
        "from_value",
        "to_value",
        "error",
    ),
    classes=REPEATABLE_ROWS.classes
    | _FIELD_CLASSES
    | frozenset(
        {
            "dmui-condition",
            "dmui-date-range",
            "dmui-date-range__fields",
            "dmui-date-range__label",
        }
    ),
)

VALUE_LIST: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/value_list.html",
    macro="value_list",
    parameters=("rows", "tones", "words", "name"),
    classes=frozenset(
        {
            "dmui-field",
            "dmui-field--check",
            "dmui-field__box",
            "dmui-field__check",
            "dmui-field__control",
            "dmui-field__error",
            "dmui-field__label",
            "dmui-value-list",
            "dmui-value-list__label",
            "dmui-value-list__meaning",
            "dmui-value-list__move",
            "dmui-value-list__move-button",
            "dmui-value-list__order",
            "dmui-value-list__required",
            "dmui-value-list__row",
            "dmui-value-list__rows",
        }
    )
    | STATUS_BADGE.classes,
)

PREFORMATTED_TEXT: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/preformatted_text.html",
    macro="preformatted_text",
    parameters=("label", "text", "lines"),
    classes=frozenset({"dmui-preformatted"}),
)

PREVIEW_FRAME: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/preview_frame.html",
    macro="preview_frame",
    parameters=("title", "document"),
    classes=frozenset({"dmui-preview-frame"}),
)

#: What the map components emit of `map_frame`: the ready frame only.
_READY_FRAME_CLASSES: Final[frozenset[str]] = MAP_FRAME.classes - {
    "dmui-map-frame--loading",
    "dmui-map-frame--empty",
    "dmui-map-frame--error",
    "dmui-map-frame__state-title",
    "dmui-map-frame__state-message",
}

MAP_VIEW: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/map_view.html",
    macro="map_view",
    parameters=(
        "map_id",
        "label",
        "words",
        "features",
        "background",
        "data_url",
        "refresh_seconds",
        "choose",
        "options",
    ),
    classes=_READY_FRAME_CLASSES
    | frozenset(
        {
            "dmui-button",
            "dmui-field",
            "dmui-field__control",
            "dmui-field__label",
            "dmui-map",
            "dmui-map__caption",
            "dmui-map__choose",
            "dmui-map__empty",
            "dmui-map__pin",
            "dmui-map__pin--circle",
            "dmui-map__pin--diamond",
            "dmui-map__pin--info",
            "dmui-map__pin--negative",
            "dmui-map__pin--neutral",
            "dmui-map__pin--positive",
            "dmui-map__pin--ring",
            "dmui-map__pin--square",
            "dmui-map__pin--warning",
            "dmui-map__shape",
            "dmui-map__shape--info",
            "dmui-map__shape--line",
            "dmui-map__shape--negative",
            "dmui-map__shape--neutral",
            "dmui-map__shape--positive",
            "dmui-map__shape--warning",
            "dmui-map__show",
            "dmui-map__failed",
            "dmui-map__legend",
            "dmui-map__list",
            "dmui-map__note",
            "dmui-map__sort",
            "dmui-map__surface",
            "dmui-map__table",
            "dmui-map__toggle",
        }
    ),
)

MAP_PLAYBACK: Final[ComponentContract] = ComponentContract(
    template="dotmac_ui/components/map_playback.html",
    macro="map_playback",
    parameters=(
        "map_id",
        "label",
        "words",
        "units",
        "action",
        "unit",
        "day",
        "track",
        "background",
        "options",
        "time_zone",
    ),
    classes=_READY_FRAME_CLASSES
    | frozenset(
        {
            "dmui-button",
            "dmui-field",
            "dmui-field__control",
            "dmui-field__label",
            "dmui-map",
            "dmui-map__empty",
            "dmui-map__failed",
            "dmui-map__list",
            "dmui-map__note",
            "dmui-map__show",
            "dmui-map__surface",
            "dmui-map__table",
            "dmui-playback",
            "dmui-playback__caption",
            "dmui-playback__choose",
            "dmui-playback__controls",
            "dmui-playback__now",
            "dmui-playback__slider",
        }
    ),
)

COMPONENTS: Final[tuple[ComponentContract, ...]] = (
    EMPTY_STATE,
    MAP_FRAME,
    MAP_VIEW,
    MAP_PLAYBACK,
    DASHBOARD_GRID,
    DASHBOARD_PANEL,
    METRIC_CARD,
    NOTICE_BANNER,
    DASHBOARD_LINE_CHART,
    NOTIFICATION_TOAST,
    STATUS_BADGE,
    PAGE_FRAME,
    WORKSPACE_MENU,
    FILTER_FORM,
    DATA_TABLE,
    PAGINATION,
    LIST_TABS,
    LIST_TOOLBAR,
    ACTION_PARTS,
    FIGURES,
    SETTINGS_FRAME,
    BRAND_MARK,
    ENTITY_LINK,
    RELATION_PANEL,
    QUICK_VIEW,
    FORM_FIELDS,
    SHELL_PARTS,
    RECORD_LAYOUT,
    LOGIN_CARD,
    LIST_EMPTY,
    MESSAGE_HOST,
    LIST_REFRESH,
    CHANGE_PREVIEW,
    STEP_LIST,
    BAR_LIST,
    REPEATABLE_ROWS,
    MATCH_NAMES,
    FILTER_ADVANCED,
    VALUE_LIST,
    PREFORMATTED_TEXT,
    PREVIEW_FRAME,
)


@lru_cache(maxsize=1)
def template_dir() -> Path:
    """The directory to add to the host's Jinja search path.

    Resolved by PACKAGE PATH, never by CWD — an installed wheel lives outside
    every assembly's working directory, the same reason `static_dir()` works
    the way it does.
    """
    return _TEMPLATE_DIR


def component_classes() -> frozenset[str]:
    """Every `.dmui-*` class published by any component, as one set."""
    return frozenset().union(*(component.classes for component in COMPONENTS))


__all__ = [
    "BAR_LIST",
    "COMPONENTS",
    "PREFORMATTED_TEXT",
    "PREVIEW_FRAME",
    "DASHBOARD_GRID",
    "DASHBOARD_LINE_CHART",
    "DASHBOARD_PANEL",
    "EMPTY_STATE",
    "MAP_FRAME",
    "MAP_VIEW",
    "MAP_PLAYBACK",
    "MATCH_NAMES",
    "METRIC_CARD",
    "NOTICE_BANNER",
    "NOTIFICATION_TOAST",
    "STATUS_BADGE",
    "PAGE_FRAME",
    "WORKSPACE_MENU",
    "FILTER_FORM",
    "DATA_TABLE",
    "PAGINATION",
    "LIST_TABS",
    "LIST_TOOLBAR",
    "ACTION_PARTS",
    "FIGURES",
    "SETTINGS_FRAME",
    "BRAND_MARK",
    "LIST_EMPTY",
    "MESSAGE_HOST",
    "LIST_REFRESH",
    "CHANGE_PREVIEW",
    "STEP_LIST",
    "REPEATABLE_ROWS",
    "FILTER_ADVANCED",
    "VALUE_LIST",
    "ENTITY_LINK",
    "RELATION_PANEL",
    "QUICK_VIEW",
    "FORM_FIELDS",
    "SHELL_PARTS",
    "RECORD_LAYOUT",
    "LOGIN_CARD",
    "TEMPLATE_NAMESPACE",
    "ComponentContract",
    "component_classes",
    "template_dir",
]
