"""Identity records are defined and get no list until reviewed."""

from __future__ import annotations

import dotmac_kernel.record_kinds  # noqa: F401
import pytest
from dotmac_kernel.booking import BookingOrder
from dotmac_kernel.consent_models import CommunicationSuppression
from dotmac_kernel.doctype import KindError, refuse_unlisted
from dotmac_kernel.machine_models import MachineCredential
from dotmac_kernel.models import AccessHold, AccessLink, PortalAccess, Role


@pytest.mark.parametrize(
    "model",
    [
        Role,
        PortalAccess,
        MachineCredential,
        AccessHold,
        AccessLink,
        CommunicationSuppression,
        BookingOrder,
    ],
)
def test_a_list_of_an_identity_record_is_refused(model: type) -> None:
    with pytest.raises(KindError, match="until reviewed"):
        refuse_unlisted(model.__table__)
