"""Web-portal conventions (Task 8): templates + web.py import hygiene.

Three independent static checks, all belt-and-suspenders alongside runtime
behavior (nothing here talks to the DB or the app):

1. Every legacy admin/auth/platform page and every declared v2 surface-package
   template either `{% extends %}`s a layout (the full-page templates) or is an
   `_`-prefixed fragment (an htmx partial, never rendered standalone — see
   e.g. `app.features.parties.web.index`'s HX-Request branch). A template
   that is neither is an orphaned convention violation: either it forgot to
   extend a layout, or it's a fragment that should be renamed with the `_`
   prefix so the convention is visible from the filename alone.
2. A native `<form method="post">` carries a hidden `csrf_token`. htmx may
   additionally supply the header through `static/js/csrf.js`, but native HTML
   is a supported transport rather than a framework violation. Jinja/HTML
   comments are stripped before scanning so prose cannot satisfy the guard.
3. `| safe` may appear ONLY when a comment on the same line or one of the
   preceding lines mentions "sanitiz" (sanitize/sanitizer/sanitized).
   **There are ZERO usages today.** The one that existed — the `custom_css`
   preview in `templates/admin/settings/branding.html` — went away with
   tenant-supplied CSS on 2026-08-13 (ADR-0006 D8). A guard over an empty set
   passes for the wrong reason, so `test_the_safe_filter_guard_still_bites`
   is the sensitivity proof that it would still fire (ADR-0018: a detector
   with no proof it fires is indistinguishable from a blind one). Keep the
   guard: the rule is about the NEXT `| safe`, not the last one.
4. Templates contain no inline script block or `on*=` event handler. The CSP
   grants neither unsafe script mechanism, so these would ship as silently
   broken controls as well as weakening pressure on the policy.
5. Every `app/features/<name>/web.py` imports only `dotmac_kernel.*` and its OWN
   feature's `app.features.<name>.*` — belt-and-suspenders alongside the
   import-linter "Features are independent of each other" contract
   (`pyproject.toml`), which covers `router.py` too but is a config file, not
   a test that runs in the fast unit/architecture suite by itself; this
   gives immediate, in-repo feedback without invoking `make lint-imports`.
6. Every rendered `*_at` timestamp passes through the locale-aware date/time
   filters.

The security checks scan every template in every root composed by the reference
assembly, including design-system component data. The full-page/fragment shape
additionally scans every template package declared by a v2 surface, regardless
of its directory names. The import scan skips relative imports (import-linter
is the authoritative parallel contract).

WHERE THE TEMPLATES LIVE. Not in one directory, and no longer in the assembly at
all. They are PACKAGE DATA in every package that ships a portal surface: the
kernel's own screens, and each installed module's (ADR-0006 M1 —
`dotmac-template-studio` is the first). `TEMPLATE_ROOTS` below is derived from
the checked-in product assembly and its surface declarations; adding a composed
module is therefore enrollment, not a second hand-maintained list.

That last test exists because this suite HAD silently gone vacuous: the root
constant was `PROJECT_ROOT / "templates"`, which stopped existing when the
templates moved into the kernel package, and four checks went on passing while
walking an empty set. A guard that reports success over nothing is worse than no
guard, because it also reports coverage.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import dotmac_ui
from dotmac_kernel.templating import templates
from jinja2 import Environment, nodes

from app.assembly import assembly

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _surface_template_roots() -> tuple[Path, ...]:
    return tuple(
        surface.templates.root
        for manifest in assembly.modules
        for surface in getattr(manifest, "web_surfaces", ())
        if surface.templates is not None
    )


def _composed_template_roots() -> tuple[Path, ...]:
    values = [
        PROJECT_ROOT / "packages/dotmac-kernel/src/dotmac_kernel/templates",
        *assembly.packaged_template_dirs,
        *_surface_template_roots(),
    ]
    if assembly.assembly_template_dir is not None:
        values.append(assembly.assembly_template_dir)
    return tuple(dict.fromkeys(path.resolve() for path in values))


TEMPLATE_ROOTS = _composed_template_roots()


def _glob_all(pattern: str) -> list[Path]:
    return sorted(p for root in TEMPLATE_ROOTS for p in root.glob(pattern))


# ---------------------------------------------------------------------------
# 1. Every admin/auth template extends a layout or is an `_`-prefixed
#    fragment.
# ---------------------------------------------------------------------------


def _admin_and_auth_templates() -> list[Path]:
    # `platform/**` joined admin/auth when the platform administration
    # surface landed (step 6) — CLAUDE.md's scope-disclosure rule requires
    # extending these globs in the SAME task that adds a new portal surface,
    # or it silently escapes every convention check below.
    return (
        _glob_all("admin/**/*.html")
        + _glob_all("auth/*.html")
        + _glob_all("platform/**/*.html")
    )


def _declared_surface_templates() -> list[Path]:
    return sorted(
        path for root in _surface_template_roots() for path in root.rglob("*.html")
    )


def test_the_platform_surface_is_in_scope() -> None:
    """The scope-disclosure rule, asserted rather than trusted.

    A new portal surface escapes every check in this file until its templates
    are added to the scan. Naming `platform` explicitly means a future surface
    that forgets to do so fails here rather than shipping unchecked.
    """
    scanned = {p.name for p in _admin_and_auth_templates()}
    assert "login.html" in scanned
    assert any(
        "platform" in str(p) for p in _admin_and_auth_templates()
    ), "the platform administration templates are not being scanned"


def test_template_scan_is_not_vacuous() -> None:
    """Every check below is only as good as the set it walks.

    Asserting on the set — rather than trusting a glob — is what keeps a moved
    template directory from turning this whole file into a green no-op, which is
    exactly what happened once already (see the module docstring).
    """
    missing = [str(root) for root in TEMPLATE_ROOTS if not root.is_dir()]
    assert (
        not missing
    ), f"TEMPLATE_ROOTS names a directory that does not exist: {missing}"
    assert _admin_and_auth_templates(), (
        "no admin/auth templates found under any TEMPLATE_ROOT — the scan is "
        "vacuous and every convention check below is passing over nothing"
    )
    assert _template_files(), "no templates found under any TEMPLATE_ROOT"
    assert _declared_surface_templates(), "no declared v2 surface templates found"


def test_every_admin_or_auth_template_extends_a_layout_or_is_a_fragment() -> None:
    violations: list[str] = []
    for path in _admin_and_auth_templates():
        rel = str(path.relative_to(PROJECT_ROOT))
        if path.name.startswith("_"):
            continue
        text = path.read_text(encoding="utf-8")
        if "{% extends" not in text:
            violations.append(rel)
    assert not violations, (
        "Template(s) neither extend a layout nor use the `_`-prefixed "
        "fragment naming convention:\n" + "\n".join(violations)
    )


def _neither_page_nor_fragment(sources: dict[str, str]) -> list[str]:
    """Templates (by path under their root) that are a loose page.

    A module may ship the facet shell itself (the staff workspace does): a whole
    document that other templates extend. It has nothing to extend, so the rule
    as first written named the shell it is about.
    """
    extended = {
        name
        for source in sources.values()
        for name in re.findall(r"""{%-?\s*extends\s+["']([^"']+)["']""", source)
    }
    return sorted(
        path
        for path, source in sources.items()
        if not Path(path).name.startswith("_")
        and "{% extends" not in source
        and not (
            "<!doctype html>" in source.lower()
            and any(name.split("/", 1)[-1] == path for name in extended)
        )
    )


def test_only_a_whole_document_that_is_extended_counts_as_a_shell() -> None:
    page = {"p.html": '{% extends "ns/shell.html" %}'}
    shell = "<!doctype html><html></html>"
    assert _neither_page_nor_fragment(page | {"shell.html": shell}) == []
    assert _neither_page_nor_fragment(page | {"other.html": shell}) == ["other.html"]
    loose = page | {"shell.html": "<div></div>"}
    assert _neither_page_nor_fragment(loose) == ["shell.html"]


def test_declared_surface_templates_are_full_pages_or_named_fragments() -> None:
    violations: list[str] = []
    for root in _surface_template_roots():
        sources = {
            path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
            for path in root.rglob("*.html")
        }
        violations += [
            str((root / name).relative_to(PROJECT_ROOT))
            for name in _neither_page_nor_fragment(sources)
        ]
    assert not violations, (
        "Declared surface template(s) neither extend the facet shell nor use "
        "the `_` fragment prefix:\n" + "\n".join(violations)
    )


# ---------------------------------------------------------------------------
# 2. Every native POST form carries the hidden CSRF transport.
# ---------------------------------------------------------------------------

_JINJA_COMMENT = re.compile(r"\{#.*?#\}", re.DOTALL)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_FORM = re.compile(r"<form\b(?P<open>[^>]*)>(?P<body>.*?)</form\s*>", re.I | re.S)
_METHOD_POST = re.compile(r"""method\s*=\s*["']post["']""", re.IGNORECASE)
# The shared `csrf_field` macro writes that hidden input. It counts only where
# the template imports it from dotmac-ui; the planted case renders it.
_SHARED_CSRF_IMPORT = re.compile(
    r"""{%-?\s*from\s+["']dotmac_ui/components/form_fields\.html["']\s+import\b"""
    r"""[^%]*\bcsrf_field\b"""
)
_SHARED_CSRF_CALL = re.compile(r"{{-?\s*csrf_field\(\s*csrf_token\b")
_HIDDEN_CSRF = re.compile(
    r"<input\b(?=[^>]*\btype\s*=\s*['\"]hidden['\"])(?=[^>]*\bname\s*=\s*['\"]csrf_token['\"])[^>]*>",
    re.I | re.S,
)


def _blank_out(match: re.Match[str]) -> str:
    """Replace a matched comment with newlines only, preserving line numbers
    so callers that report a 1-based `lineno` against the ORIGINAL text stay
    accurate even after stripping.
    """
    return "\n" * match.group(0).count("\n")


def _strip_comments(text: str) -> str:
    """Drop Jinja `{# #}` and HTML `<!-- -->` comments before scanning —
    several templates deliberately document the `method="post"`/`| safe`
    anti-patterns in prose (see module docstring) and must NOT trip these
    checks. Line numbers are preserved (comments are blanked, not removed).
    """
    return _HTML_COMMENT.sub(_blank_out, _JINJA_COMMENT.sub(_blank_out, text))


def _carries_csrf(template: str, form_body: str) -> bool:
    return bool(
        _HIDDEN_CSRF.search(form_body)
        or (
            _SHARED_CSRF_IMPORT.search(template) and _SHARED_CSRF_CALL.search(form_body)
        )
    )


def test_only_the_imported_shared_macro_counts_as_csrf_transport() -> None:
    imported = '{% from "dotmac_ui/components/form_fields.html" import csrf_field %}'
    call = "{{ csrf_field(csrf_token) }}"
    assert _carries_csrf(imported, call)
    assert not _carries_csrf("", call)
    assert not _carries_csrf(imported, "{{ csrf_field(other) }}")
    assert not _carries_csrf(imported, "<input name='q'>")
    macro = Environment(autoescape=True).from_string(
        (dotmac_ui.template_dir() / "dotmac_ui/components/form_fields.html").read_text(
            encoding="utf-8"
        )
    )
    assert _HIDDEN_CSRF.search(str(macro.module.csrf_field("t")))


def test_native_post_forms_carry_hidden_csrf_proof() -> None:
    violations: list[str] = []
    native_forms: list[str] = []
    for path in _template_files():
        text = _strip_comments(path.read_text(encoding="utf-8"))
        for form in _FORM.finditer(text):
            if not _METHOD_POST.search(form.group("open")):
                continue
            label = str(path.relative_to(PROJECT_ROOT))
            native_forms.append(label)
            if not _carries_csrf(text, form.group("body")):
                violations.append(label)
    assert native_forms, "native POST form CSRF scan is vacuous"
    assert not violations, (
        "Native POST form(s) omit the hidden csrf_token transport:\n"
        + "\n".join(sorted(set(violations)))
    )


# ---------------------------------------------------------------------------
# 3. `| safe` only alongside a "sanitiz*"-mentioning comment nearby.
# ---------------------------------------------------------------------------

_SAFE_FILTER = re.compile(r"\|\s*safe\b")
_SANITIZE_MENTION = re.compile(r"sanitiz", re.IGNORECASE)
# How many preceding lines (inclusive of the `| safe` line itself) count as
# "nearby" — generous enough to cover a multi-line `{# ... #}` comment block
# like branding.html's (8 lines above the `| safe` usage), not so generous
# that an unrelated sanitize-mention elsewhere in the file would satisfy it.
_NEARBY_LINES = 12


def test_safe_filter_only_used_with_a_sanitize_comment_nearby() -> None:
    violations: list[str] = []
    for path in _template_files():
        original_text = path.read_text(encoding="utf-8")
        original_lines = original_text.splitlines()
        # Detect REAL `| safe` usages against the comment-stripped text (a
        # comment merely mentioning the string, e.g. rbac/audit.html's "no
        # `| safe` is used" prose, must not count as a usage) — but search
        # for the justifying "sanitiz*" mention against the ORIGINAL text,
        # since that mention lives inside the very comment that would
        # otherwise get stripped.
        stripped_lines = _strip_comments(original_text).splitlines()
        for lineno, stripped_line in enumerate(stripped_lines, start=1):
            if not _SAFE_FILTER.search(stripped_line):
                continue
            window_start = max(0, lineno - _NEARBY_LINES)
            window = "\n".join(original_lines[window_start:lineno])
            if not _SANITIZE_MENTION.search(window):
                violations.append(
                    f"{path.relative_to(PROJECT_ROOT)}:{lineno}: "
                    f"{original_lines[lineno - 1].strip()}"
                )
    assert not violations, (
        "`| safe` used without a nearby comment mentioning `sanitiz*` — "
        "either thread the value through a real sanitizer and document it, "
        "or drop `| safe`:\n" + "\n".join(violations)
    )


def test_the_safe_filter_guard_still_bites() -> None:
    """Sensitivity proof for a guard whose real-world match set is now empty.

    Retiring `custom_css` removed the only `| safe` in the tree. Without this,
    `test_safe_filter_only_used_with_a_sanitize_comment_nearby` would pass on
    zero templates forever and nobody would notice it had stopped meaning
    anything — the exact failure mode ADR-0018 names.
    """
    undocumented = "<style>{{ brand.custom_css | safe }}</style>"
    documented = "{# sanitized upstream #}\n<style>{{ x | safe }}</style>"

    def _flags(text: str) -> bool:
        lines = _strip_comments(text).splitlines()
        original = text.splitlines()
        for lineno, line in enumerate(lines, start=1):
            if not _SAFE_FILTER.search(line):
                continue
            window = "\n".join(original[max(0, lineno - _NEARBY_LINES) : lineno])
            if not _SANITIZE_MENTION.search(window):
                return True
        return False

    assert _flags(undocumented), "the guard missed an undocumented `| safe`"
    assert not _flags(documented), "the guard false-positived on a documented one"


# ---------------------------------------------------------------------------
# 4. CSP-compatible authoring: no inline script or event handler.
# ---------------------------------------------------------------------------

_INLINE_SCRIPT = re.compile(r"<script\b(?![^>]*\bsrc\s*=)[^>]*>", re.I | re.S)
_INLINE_EVENT = re.compile(r"\son[a-z][a-z0-9_-]*\s*=", re.I)


def _inline_script_violation(text: str) -> bool:
    stripped = _strip_comments(text)
    return bool(_INLINE_SCRIPT.search(stripped) or _INLINE_EVENT.search(stripped))


def test_composed_templates_require_no_unsafe_script_grant() -> None:
    violations = [
        str(path.relative_to(PROJECT_ROOT))
        for path in _template_files()
        if _inline_script_violation(path.read_text(encoding="utf-8"))
    ]
    assert not violations, (
        "Composed template(s) contain inline script/event handlers that the "
        "strict CSP refuses:\n" + "\n".join(violations)
    )


def test_inline_script_guard_has_sensitivity_proof() -> None:
    assert _inline_script_violation("<script>run()</script>")
    assert _inline_script_violation('<button onclick="run()">run</button>')
    assert not _inline_script_violation('<script src="/static/app.js"></script>')


# ---------------------------------------------------------------------------
# 5. Every app/features/<name>/web.py imports only dotmac_kernel + its own
#    feature.
# ---------------------------------------------------------------------------


# Installed MODULE packages that ship a `web.py`. A module is held to the same
# import rule as a feature, one level up: it may import `dotmac_kernel.*` and its
# OWN package, never the assembly and never another module.
MODULE_PACKAGE_ROOTS: tuple[Path, ...] = (
    PROJECT_ROOT / "packages/dotmac-template-studio/src/dotmac_template_studio",
)


def _web_py_files() -> list[Path]:
    return sorted((PROJECT_ROOT / "app" / "features").glob("*/web.py")) + sorted(
        root / "web.py" for root in MODULE_PACKAGE_ROOTS if (root / "web.py").is_file()
    )


def _own_feature_name(path: Path) -> str:
    # app/features/<name>/web.py -> <name>
    # <module package>/web.py     -> the package name (e.g. dotmac_template_studio)
    return path.parent.name


def _imported_module_names(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules.append(node.module)
    return modules


def _is_allowed_app_import(module: str, own_feature: str) -> bool:
    if module == "dotmac_kernel" or module.startswith("dotmac_kernel."):
        return True
    # An installed module's own package — `own_feature` is the package name for
    # a module `web.py`, and importing itself is exactly what is allowed.
    if module == own_feature or module.startswith(f"{own_feature}."):
        return True
    own_prefix = f"app.features.{own_feature}"
    return module == own_prefix or module.startswith(f"{own_prefix}.")


def test_web_py_imports_only_its_own_feature_and_core() -> None:
    violations: list[str] = []
    for path in _web_py_files():
        own_feature = _own_feature_name(path)
        for module in _imported_module_names(path):
            if not module.startswith("app."):
                continue
            if not _is_allowed_app_import(module, own_feature):
                violations.append(
                    f"{path.relative_to(PROJECT_ROOT)} imports {module!r} "
                    f"(only dotmac_kernel.* and app.features.{own_feature}.* allowed)"
                )
    assert not violations, (
        "web.py module(s) importing outside their own feature + dotmac_kernel "
        "(features must stay independent of each other):\n" + "\n".join(violations)
    )


# ---------------------------------------------------------------------------
# 6. Every `*_at` timestamp render goes through local_datetime/local_date
#    (Task 2: tenant display settings).
#
# AST-based, not a substring match: a prior version of this check scanned
# each `{{ ... }}` expression's raw text for `\w+_at\b` and then just tested
# whether the literal substring "local_date" appeared ANYWHERE in that same
# expression. That's bypassable — `{{ x.created_at | default("local_datetime") }}`
# and `{{ x.created_at if local_date_format else "" }}` both contain the
# substring "local_date" without the `created_at` attribute ever actually
# being piped through the real filter, so the old check silently accepted
# them (see `test_timestamp_filter_check_catches_bypass_attempts` below,
# which pins this against the app's REAL Jinja environment).
#
# This walks the parsed AST (`templates.env.parse`, the same environment
# every template actually renders through — so filter/extension behavior
# matches production) instead: only `Output` nodes (the `{{ ... }}` render
# sites) are inspected — a `{% if x.created_at %}` test expression lives on
# the `If` node directly, never inside an `Output`, so it's correctly out of
# scope (that's a truthiness check, not a render). Within each Output child
# expression, every `Getattr`/`Getitem`/`Name` node whose name matches
# `\w+_at$` must have a `Filter` node named `local_date`/`local_datetime`
# somewhere between it and the root of that expression tree.
# ---------------------------------------------------------------------------

_TIMESTAMP_NAME_RE = re.compile(r"\w+_at$")
_LOCAL_FILTER_NAMES = frozenset({"local_date", "local_datetime"})


def _template_files() -> list[Path]:
    """Every template under every `TEMPLATE_ROOT` — wider than
    `_admin_and_auth_templates()` above (which is scoped to admin/auth full
    pages) because fragments (`_*.html`, e.g. `_audit_table.html`) render
    `*_at` timestamps too and must be covered here.
    """
    return _glob_all("**/*.html")


def _timestamp_attr_name(expr: nodes.Node) -> str | None:
    """If `expr` itself renders a `*_at`-named attribute/variable, return
    its name; otherwise None. Checks `Getattr` (`x.created_at`), `Getitem`
    with a literal string key (`x["created_at"]`), and bare `Name`
    (`created_at` as a top-level template variable).
    """
    if isinstance(expr, nodes.Getattr) and _TIMESTAMP_NAME_RE.fullmatch(expr.attr):
        return expr.attr
    if isinstance(expr, nodes.Getitem):
        arg = expr.arg
        if (
            isinstance(arg, nodes.Const)
            and isinstance(arg.value, str)
            and _TIMESTAMP_NAME_RE.fullmatch(arg.value)
        ):
            return arg.value
    if isinstance(expr, nodes.Name) and _TIMESTAMP_NAME_RE.fullmatch(expr.name):
        return expr.name
    return None


def _unwrapped_timestamp_attrs(expr: nodes.Node, wrapped: bool) -> list[str]:
    """Recursively collect `*_at` attribute/name renders in `expr` that are
    NOT wrapped by a `local_date`/`local_datetime` filter at any ancestor

    Known limits (final review 2026-07-18): name-based static analysis can't
    follow aliasing, so these escape detection — `{% set y = x.created_at %}`
    / `{% with %}` rebinding then rendering the alias, `map(attribute=
    "created_at")`, `x | attr("created_at")`, and dynamic keys `x[key]`.
    No template uses these today; if you add one, apply the local_* filter
    at the render site and extend this walker (or its sensitivity test) in
    the same change.
    depth within the expression tree.

    `wrapped` is threaded down through the recursion: it becomes True only
    while descending into the piped VALUE of a `Filter` node whose name is
    `local_date`/`local_datetime` (a filter's OTHER args — e.g.
    `default(x.created_at, "fallback")`'s second argument — are siblings,
    not the piped value, and must NOT inherit that wrapped state from a
    different filter).
    """
    offenders: list[str] = []
    if isinstance(expr, nodes.Filter):
        node_wrapped = wrapped or expr.name in _LOCAL_FILTER_NAMES
        offenders.extend(_unwrapped_timestamp_attrs(expr.node, node_wrapped))
        for arg in expr.args:
            offenders.extend(_unwrapped_timestamp_attrs(arg, wrapped))
        for kwarg in expr.kwargs:
            offenders.extend(_unwrapped_timestamp_attrs(kwarg.value, wrapped))
        if expr.dyn_args is not None:
            offenders.extend(_unwrapped_timestamp_attrs(expr.dyn_args, wrapped))
        if expr.dyn_kwargs is not None:
            offenders.extend(_unwrapped_timestamp_attrs(expr.dyn_kwargs, wrapped))
        return offenders

    attr_name = _timestamp_attr_name(expr)
    if attr_name is not None and not wrapped:
        offenders.append(attr_name)

    for child in expr.iter_child_nodes():
        offenders.extend(_unwrapped_timestamp_attrs(child, wrapped))
    return offenders


def _template_offenders(source: str) -> list[str]:
    """Parse `source` with the app's real Jinja environment and return one
    `*_at` attribute name per unwrapped timestamp render found in any
    `{{ ... }}` output expression.

    Shared by the production check (`test_timestamp_renders_go_through_local_filters`)
    and the sensitivity/bypass check
    (`test_timestamp_filter_check_catches_bypass_attempts`) so both exercise
    the exact same logic — a fix to one can't silently diverge from the
    other (same structure as `_manifest_nav_coherence_failures` in
    `tests/architecture/test_feature_manifests.py`).
    """
    template_ast = templates.env.parse(source)
    offenders: list[str] = []
    for output in template_ast.find_all(nodes.Output):
        for child in output.nodes:
            offenders.extend(_unwrapped_timestamp_attrs(child, wrapped=False))
    return offenders


def test_timestamp_renders_go_through_local_filters() -> None:
    """A raw `{{ x.created_at }}` bypasses tenant display settings.

    Any `{{ ... }}` render of a `*_at` attribute/variable must be wrapped in
    `| local_datetime` or `| local_date`, checked via the real Jinja AST
    (see module docstring above section 5) rather than a substring match.
    """
    offenders: list[str] = []
    for path in _template_files():
        source = path.read_text(encoding="utf-8")
        for attr in _template_offenders(source):
            offenders.append(f"{path.relative_to(PROJECT_ROOT)}: {attr}")
    assert not offenders, (
        "Raw timestamp renders (add `| local_datetime` or `| local_date`): "
        + "; ".join(offenders)
    )


def test_timestamp_filter_check_catches_bypass_attempts() -> None:
    """Sensitivity test: prove `_template_offenders` (the SAME helper the
    production check above calls — no re-implementation to drift from it)
    catches non-literal bypasses of the local filter requirement, and does
    not false-positive on the two legit forms.

    These bypasses previously slipped past the old substring check (`"local_date"
    not in expr`) because the literal substring "local_date" appears
    SOMEWHERE in the expression even though `created_at` itself is never
    piped through the real filter:

    - `{{ x.created_at | default("local_datetime") }}` — "local_datetime"
      only appears as a fallback STRING ARGUMENT to an unrelated filter
      (`default`), not as the filter wrapping `created_at`.
    - `{{ x.created_at if local_date_format else "" }}` — "local_date" only
      appears as a substring of an unrelated variable name
      (`local_date_format`) used as a conditional test, not a filter at all.
    """
    bypasses = [
        "{{ x.created_at }}",
        '{{ x.created_at | default("local_datetime") }}',
        '{{ x.created_at if local_date_format else "" }}',
        # Multi-line variant of the conditional bypass above — proves the
        # AST-based check isn't sensitive to formatting/line breaks the way
        # a regex-over-raw-text check could be.
        '{{\n    x.created_at\n    if local_date_format\n    else ""\n}}',
    ]
    for source in bypasses:
        offenders = _template_offenders(source)
        assert offenders, f"expected this bypass attempt to be caught: {source!r}"

    legit = [
        "{{ x.created_at | local_datetime }}",
        "{{ x.created_at | local_date }}",
    ]
    for source in legit:
        offenders = _template_offenders(source)
        assert (
            not offenders
        ), f"expected legit filtered render to pass: {source!r} -> {offenders}"
