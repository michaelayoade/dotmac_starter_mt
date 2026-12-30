"""A refusal of this module, or of approvals, as the framework's pages say one."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from dotmac_approvals import ApprovalError
from dotmac_kernel.exceptions import ConflictError, ForbiddenError, NotFoundError

from dotmac_expenses.contracts import ExpensesError, NotFound, NotPermitted


@contextmanager
def refusals() -> Iterator[None]:
    try:
        yield
    except NotFound as no:
        raise NotFoundError(str(no)) from no
    except NotPermitted as no:
        raise ForbiddenError(str(no)) from no
    except (ExpensesError, ApprovalError) as no:
        raise ConflictError(str(no)) from no
