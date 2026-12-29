"""The definitions of numbering's records. Its commands write them; this says
what each is and how it ends. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    existing,
    kept,
    kind,
    text,
)

from dotmac_numbering.models import NumberDomain, NumberSeries

# No change history: numbering writes these in statements past the model,
# which a recorded table refuses.
audited(record=False)(NumberSeries)
existing(
    NumberSeries,
    kind(
        "number_series",
        "Number series",
        read="numbering.series.read",
        change="numbering.series.publish",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="series_code",
        ends=kept("numbers given from it stay explained"),
        made_by=(
            "numbering.series.format",
            "numbering.series.advance",
            "dotmac_numbering.service:_new_series",
        ),
    ),
    series_code=text("Series code", 80),
)

# No change history: numbering writes these in statements past the model,
# which a recorded table refuses.
audited(record=False)(NumberDomain)
existing(
    NumberDomain,
    kind(
        "number_domain",
        "Number domain",
        read="numbering.series.read",
        change="numbering.series.publish",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="domain_code",
        ends=kept("numbers claimed in it stay taken"),
        made_note=(
            "dotmac_numbering.replacement:_ensure_domain; made when the first "
            "series of a domain of numbers is set up, and kept as it was."
        ),
    ),
    domain_code=text("Domain code", 80),
)
