"""The two page checks a deployment description names, run inside the web
program's own container. They sign nobody in and change nothing.

    python -m dotmac_kernel.deploy_checks database --port 8000
    python -m dotmac_kernel.deploy_checks signin /admin/login --port 8000

``database``: the ready page, which answers well only when the program has read
its database and the database is at the program's version.

``signin``: the sign-in page of the company answers and asks for a password. An
installation where the first administrator is still to be made has no company and
so no such page: then the program must say just that, which it reads from its
database too.

Exit 0 passes; the reason of a failure goes to stderr.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from http.client import HTTPConnection, HTTPException

#: ``(path, host name) -> (status, text)``
Ask = Callable[[str, str], tuple[int, str]]

_SECONDS = 20


def _asker(port: int) -> Ask:
    def ask(path: str, host: str) -> tuple[int, str]:
        line = HTTPConnection("127.0.0.1", port, timeout=_SECONDS)
        try:
            line.request("GET", path, headers={"Host": host})
            answer = line.getresponse()
            return answer.status, answer.read().decode("utf-8", "replace")
        finally:
            line.close()

    return ask


def names_let_in(trusted: str, root: str) -> list[str]:
    """One name for each entry of TRUSTED_HOSTS: the program refuses any other
    before it looks further. The platform's own name is no company's."""
    names = [one.strip().lower() for one in trusted.split(",") if one.strip()]
    made = ["nobody" + one[1:] if one.startswith("*") else one for one in names]
    return [one for one in made if one != root] or ([] if names else ["nobody.invalid"])


def company_hosts() -> list[str]:
    """The names the companies of this installation answer to; [] while there is
    none."""
    from sqlalchemy import select

    from dotmac_kernel.config import settings
    from dotmac_kernel.models import Tenant, TenantDomain
    from dotmac_kernel.session_runtime import resolve_database_runtime

    root = settings.platform_root_domain.lower().lstrip(".")
    with resolve_database_runtime().resolver_session() as db:
        live = (Tenant.is_active.is_(True), Tenant.deleted_at.is_(None))
        own = db.scalars(
            select(TenantDomain.domain)
            .join(Tenant, TenantDomain.tenant_id == Tenant.id)
            .where(TenantDomain.verified_at.is_not(None), *live)
            .order_by(TenantDomain.domain)
        ).all()
        slugs = db.scalars(select(Tenant.slug).where(*live).order_by(Tenant.slug)).all()
    return [*own, *(f"{slug}.{root}" for slug in slugs)]


def database_fault(ask: Ask, let_in: Sequence[str]) -> str:
    if not let_in:
        return "TRUSTED_HOSTS lets no company's name in"
    status, text = ask("/health/ready", let_in[0])
    if status == 200 and json.loads(text).get("status") == "ok":
        return ""
    return f"the ready page answers {status}"


def signin_fault(
    ask: Ask, path: str, hosts: Sequence[str], let_in: Sequence[str]
) -> str:
    if not let_in:
        return "TRUSTED_HOSTS lets no company's name in"
    if not hosts:
        status, text = ask(path, let_in[0])
        if status == 404 and '"tenant_not_found"' in text:
            return ""
        return f"no company yet, and the program answers {status} instead of saying so"
    said = []
    # an entry that is no pattern may be the address the installer gave it
    for host in dict.fromkeys((*hosts, *let_in)):
        status, text = ask(path, host)
        if status == 200 and 'type="password"' in text:
            return ""
        said.append(str(status))
    return f"no sign-in page for any name of the company: {', '.join(said)}"


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m dotmac_kernel.deploy_checks")
    kinds = parser.add_subparsers(dest="kind", required=True)
    for kind in ("database", "signin"):
        one = kinds.add_parser(kind)
        one.add_argument("--port", type=int, default=8000)
        if kind == "signin":
            one.add_argument("path")
    args = parser.parse_args(argv)
    ask = _asker(args.port)
    try:
        from dotmac_kernel.config import settings

        root = settings.platform_root_domain.lower().lstrip(".")
        let_in = names_let_in(settings.trusted_hosts, root)
        fault = (
            database_fault(ask, let_in)
            if args.kind == "database"
            else signin_fault(ask, args.path, company_hosts(), let_in)
        )
    except (OSError, HTTPException, ValueError) as error:
        fault = f"the program does not answer ({type(error).__name__})"
    except Exception as error:  # a database's own text is not repeated
        fault = f"the check could not be made ({type(error).__name__})"
    if fault:
        print(f"failed: {fault}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - process entry point
    sys.exit(main(sys.argv[1:]))


__all__ = ["company_hosts", "database_fault", "names_let_in", "signin_fault"]
