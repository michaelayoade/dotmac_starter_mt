"""Public surface for ``dotmac-reporting`` (general layer).

Optional steps live in a subpackage of their own.

The figure names load on first use: they bring the stored exports, and with them
the files module, which a caller of the writers (``tabular``) does not need.
"""

from typing import TYPE_CHECKING

from dotmac_reporting import kernel_text  # noqa: F401  (refuses early)
from dotmac_reporting.contracts import *  # noqa: F403
from dotmac_reporting.contracts import __all__ as _contracts_all
from dotmac_reporting.datasets import (
    Dataset,
    DatasetPage,
    DatasetQuery,
    DatasetReader,
    Viewer,
    datasets_for,
)
from dotmac_reporting.errors import (
    ReportingConflict,
    ReportingNotFound,
    ReportingRefused,
)
from dotmac_reporting.migrations import versions_dir

if TYPE_CHECKING:
    from dotmac_reporting.figures import (
        Figures,
        ReportDefinition,
        ReportShape,
        Total,
    )

_FIGURES = frozenset({"Figures", "ReportDefinition", "ReportShape", "Total"})


def __getattr__(name: str) -> object:
    if name in _FIGURES:
        from dotmac_reporting import figures

        return getattr(figures, name)
    # Read when first asked for: the release gate resolves it on the installed
    # package, and importing a submodule must not build it.
    if name == "module":
        from dotmac_reporting.manifest import module

        return module
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__version__ = "0.1.0a1"

__all__ = [
    *_contracts_all,
    "Dataset",
    "Figures",
    "ReportDefinition",
    "ReportShape",
    "Total",
    "DatasetPage",
    "DatasetQuery",
    "DatasetReader",
    "Viewer",
    "datasets_for",
    "ReportingConflict",
    "ReportingNotFound",
    "ReportingRefused",
    "__version__",
    "versions_dir",
]
