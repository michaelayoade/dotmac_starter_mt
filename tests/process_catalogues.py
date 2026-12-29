"""Composing an app or a module installs process-wide catalogues; put the previous
ones back. A fixture that installs its own takes `kept_catalogues`
(conftest)."""

from __future__ import annotations

import importlib
from collections.abc import Iterator
from contextlib import contextmanager

_MODULES = (
    "permissions",
    "audit_actions",
    "outbox_event_types",
    "capabilities",
    "flags",
    "setting_domains",
    "setting_value_types",
    "setting_scopes",
    "settings_resolver",
    "source_applications",
    "templating",
    "prerequisites",
    "contributions",
    "planes",
    "records",
    "monitoring.redaction",
)


@contextmanager
def restored_process_catalogues() -> Iterator[None]:
    modules = [importlib.import_module(f"dotmac_kernel.{m}") for m in _MODULES]
    saved = [dict(vars(m)) for m in modules]
    contents = [
        (value, value.copy())
        for values in saved
        for name, value in values.items()
        if isinstance(value, dict | list | set) and not name.startswith("__")
    ]
    env = importlib.import_module("dotmac_kernel.templating").templates.env
    loader, template_globals = env.loader, dict(env.globals)
    try:
        yield
    finally:
        for container, before in contents:
            container.clear()
            if isinstance(container, list):
                container.extend(before)
            else:
                container.update(before)
        for module, values in zip(modules, saved, strict=True):
            vars(module).update(values)
        env.loader = loader
        env.globals.clear()
        env.globals.update(template_globals)
