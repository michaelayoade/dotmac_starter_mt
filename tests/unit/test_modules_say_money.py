"""A module with an amount or a currency in a table says it keeps money, or is
named here with why not: an unsaid one could be switched off with its rows."""

import re
from pathlib import Path

from dotmac_kernel.testing.money_checks import ALSO_MODULES

NOT_MONEY = {
    "analytics": "measures in a currency, worked out from other modules",
    "approvals": "the amounts asked about are kept by the module that asks",
    "campaigns": "a planned budget, nothing owed or paid",
    "compliance-reporting": (
        "figures of other modules and applications, copied to be read; "
        "nothing is booked from them"
    ),
    "fx-policy": "rates",
    "media-observations": "what a platform reported, nothing owed or paid",
    "people": "hourly rates, nothing owed or paid",
    "projects": "a budget is a plan",
}
_FIGURE = re.compile(
    r"\bamount\(\s*['\"]|^\s+\w*(?<!con)currency\w*\s*:\s*Mapped", re.M
)
PACKAGES = Path(__file__).resolve().parents[2] / "packages"


def test_a_module_with_money_figures_says_so() -> None:
    silent = []
    for package in PACKAGES.glob("dotmac-*"):
        name = package.name.removeprefix("dotmac-")
        files = [
            f
            for f in package.glob("src/*/**/*.py")
            if not {"migrations", "alembic"} & set(f.parts)
        ]
        texts = [f.read_text() for f in files]
        if not any("__tablename__" in t and _FIGURE.search(t) for t in texts):
            continue
        # a module may declare its manifest in `declared.py`
        manifest = "".join(
            f.read_text() for f in files if f.name in {"manifest.py", "declared.py"}
        )
        if "money_tables" in manifest or "keeps_money" in manifest:
            continue
        if name not in NOT_MONEY and name.replace("-", "_") not in ALSO_MODULES:
            silent.append(name)
    assert silent == []
