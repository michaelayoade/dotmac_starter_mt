"""The ticket screens: lists, records, wording, staff pages and the JSON router.

Part of ticketing. Needs a kernel and a UI newer than the core's floor, and
``dotmac-records`` and ``dotmac-files`` (the ``screens`` extra). Nothing in the
core imports it, and an import test holds that. Import
``dotmac_ticketing.screens.manifest`` to get the whole module.
"""


def __getattr__(name: str) -> object:
    """``module``, read when first asked for: importing a submodule must not
    build it."""
    if name == "module":
        from dotmac_ticketing.screens.manifest import module

        return module
    raise AttributeError(name)
