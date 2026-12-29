"""D-567: a bounced payment of a customer who pays after use is said, to the
customer and to the staff who keep the accounts."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_billing import money_back, papers
from dotmac_billing.manifest import module
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in


def test_both_are_told_once_with_the_open_invoices(monkeypatch) -> None:
    told: list[tuple[str, dict[str, str], str]] = []
    customer, account, settlement = uuid4(), uuid4(), uuid4()
    for name, hook in (("TELL_BOUNCE", "customer"), ("TELL_BOUNCE_STAFF", "staff")):
        monkeypatch.setattr(
            money_back,
            name,
            [lambda db, t, c, values, key, a, to=hook: told.append((to, values, key))],
        )
    monkeypatch.setattr(
        money_back,
        "customer_of_account",
        stand_in(money_back.customer_of_account, lambda *a, **k: customer),
    )
    numbers = SimpleNamespace(all=lambda: ["INV-7"])
    db = SimpleNamespace(scalars=lambda statement: numbers)

    money_back._tell_pays_later(
        db,
        SimpleNamespace(tenant_id=uuid4()),
        SimpleNamespace(id=settlement, billing_account_id=account),
        Money.of("100.00", currency("NGN")),
        [(SimpleNamespace(document_id=uuid4()), 100)],
    )

    assert [to for to, _, _ in told] == ["customer", "staff"]
    assert told[0][1] == {"amount": "NGN 100.00", "what": "INV-7"}
    assert told[0][2] == str(settlement)


def test_the_telling_is_a_setting_that_is_on() -> None:
    assert money_back.TELL_PAYS_LATER.default is True
    fields = {field.key for page in module.settings_pages for field in page.fields}
    assert money_back.TELL_PAYS_LATER.key in fields
    assert money_back.TELL_BOUNCE_STAFF == [papers._tell_staff_bounced]
