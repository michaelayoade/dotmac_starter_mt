"""Pay set up as payroll staff do it, by the forms: components, a structure,
its version and who is on it. Written new, not run.
"""

from __future__ import annotations

from datetime import date
from uuid import UUID

from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.people import Cast

#: Who sets pay up: somebody hired with the payroll role.
OFFICER = ("payroll officer", "payroll")

#: What setting pay up takes, where a walk still names rights.
SETUP_PAY = frozenset(
    {
        f"payroll.{name}.{verb}"
        for name in (
            "pay_component",
            "pay_structure",
            "pay_structure_version",
            "pay_assignment",
            "pay_rate",
            "pay_rate_band",
            "component_source",
            "pay_agreement",
        )
        for verb in ("read", "change")
    }
)


def component(
    cast: Cast,
    held: Held,
    key: str,
    code: str,
    sort: str,
    *,
    expense: str = "",
    owed: str = "",
    owed_to: str = "",
) -> None:
    with cast.acting(*OFFICER) as ctx:
        make(
            ctx,
            held,
            f"{key}:component:{code}",
            f"component:{code}",
            "pay_component",
            given={
                "new_code": code,
                "new_name": code,
                "new_kind": sort,
                "expense_account": expense,
                "owed_account": owed,
                "owed_to": owed_to,
            },
        )


def structure(
    cast: Cast,
    held: Held,
    key: str,
    first: date,
    net_account: str,
    basic: str,
    *more: tuple[str, bool],
) -> None:
    """A structure whose first version holds ``basic`` and each of ``more``:
    ``(component code, recovered from the person)``."""
    with cast.acting(*OFFICER) as ctx:
        make(
            ctx,
            held,
            f"{key}:structure",
            "structure",
            "pay_structure",
            given={"new_code": "STAFF", "new_name": "Staff", "new_currency": "NGN"},
        )
    with cast.acting(*OFFICER) as ctx:
        make(
            ctx,
            held,
            f"{key}:version",
            "version",
            "pay_structure_version",
            given={
                "of_structure": held.ids["structure"],
                "first": first.isoformat(),
                "net_account": net_account,
                "component": held.ids[f"component:{basic}"],
                "method": "input",
                "last": "",
                "value": "",
                "bases": "",
                "order": "",
                "prorates": "false",
                "recovery": "false",
                "leave_out": "false",
            },
        )
    for code, recovered in more:
        with cast.acting(*OFFICER) as ctx:
            carry_out(
                ctx,
                kind("pay_structure_version").model,
                "set_component",
                UUID(held.ids["version"]),
                key=f"{key}:set:{code}",
                values={
                    "component": held.ids[f"component:{code}"],
                    "method": "input",
                    "recovery": "true" if recovered else "false",
                },
            )


def assign(cast: Cast, held: Held, key: str, person: UUID, first: date) -> None:
    with cast.acting(*OFFICER) as ctx:
        make(
            ctx,
            held,
            f"{key}:assignment",
            "assignment",
            "pay_assignment",
            given={
                "worker": str(person),
                "version_of": held.ids["version"],
                "first": first.isoformat(),
                "last": "",
                "their_reference": "",
            },
        )


def agree(
    cast: Cast,
    held: Held,
    key: str,
    person: UUID,
    code: str,
    amount: str,
    first: date,
    *,
    contract: str = "",
) -> None:
    with cast.acting(*OFFICER) as ctx:
        make(
            ctx,
            held,
            f"{key}:agreement:{code}",
            f"agreement:{code}",
            "pay_agreement",
            given={
                "paid_person": str(person),
                "pay_component": code,
                "amount": amount,
                "from_day": first.isoformat(),
                "contract_reference": contract,
            },
        )
