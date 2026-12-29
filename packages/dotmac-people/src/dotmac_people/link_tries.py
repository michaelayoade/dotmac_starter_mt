"""Wrong tries at a person's payslip links, over every link and address. At the
company's number no new one is made and none can be answered, until somebody
with the right opens it again."""

from __future__ import annotations

from typing import Final
from uuid import UUID

from dotmac_kernel.access_links import links_of
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy.orm import Session

from dotmac_people.models import Employee
from dotmac_people.settings import PAYSLIP_LINK_TRIES

#: The link purpose of the module composed beside payroll.
PURPOSE: Final = "people_payslip_mail.address"


def wrong_tries(db: Session, tenant_id: UUID, employee_id: UUID) -> int:
    found = links_of(db, tenant_id=tenant_id, purpose=PURPOSE, record_id=employee_id)
    return sum(link.wrong_total for link in found)


def shut(db: Session, tenant_id: UUID, employee: Employee) -> bool:
    counted = wrong_tries(db, tenant_id, employee.id) - employee.payslip_link_forgiven
    return counted >= int(resolve(db, PAYSLIP_LINK_TRIES, tenant_id=tenant_id))
