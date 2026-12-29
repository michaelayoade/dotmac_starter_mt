"""The presses that choose a device for sending set the choice on its access."""

from types import SimpleNamespace
from uuid import uuid4

from dotmac_network_control import definitions, kinds


def test_the_presses_that_choose_a_device_set_send_chosen() -> None:
    tenant = uuid4()
    plain = next(k for k in kinds.KINDS if not k.olt).code
    for press, device_type in (
        (definitions._open_olt, "olt"),
        (definitions._choose_login, plain),
    ):
        row = SimpleNamespace(
            tenant_id=tenant, device_type=device_type, send_chosen=False
        )
        ctx = SimpleNamespace(
            tenant_id=tenant, db=SimpleNamespace(get=lambda *_, row=row: row)
        )
        press(ctx, uuid4(), {})
        assert row.send_chosen is True
