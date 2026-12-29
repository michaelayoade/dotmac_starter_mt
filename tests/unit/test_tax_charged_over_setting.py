"""The limit on a supplier's tax is a plain amount. Written, not run."""

import pytest
from dotmac_tax.settings import CHARGED_OVER


@pytest.mark.parametrize("value", ["abc", "Infinity", "-1", "NaN", ""])
def test_refused(value):
    with pytest.raises(ValueError):
        CHARGED_OVER.validator(value)


@pytest.mark.parametrize("value", ["0", "1.00", "25"])
def test_taken(value):
    CHARGED_OVER.validator(value)
