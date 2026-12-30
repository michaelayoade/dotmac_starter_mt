"""Every connection to the outside goes through the integrator (rule 13).

No package but ``dotmac-integration`` and the connectors imports a network
library. Programs that run beside the app are named with their reason.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NETWORK = frozenset(
    """aiohttp asyncssh boto3 botocore ftplib http.client httpx imaplib minio
    netmiko openai anthropic paramiko poplib pycurl redis requests sentry_sdk
    smtplib ssh2 telnetlib urllib.request urllib3 websockets xmlrpc.client""".split()
)
#: ``socket`` is also the host's own name; only these reach out.
SOCKET_CALLS = frozenset({"socket", "create_connection", "getaddrinfo"})
#: Must work when the app is down, so they connect themselves.
BESIDE_THE_APP = {
    "dotmac-deploy-agent": "deploys the app",
    "dotmac-deployment-foundation": "prepares and checks the host",
}
#: Still to move behind a connection, with who owes it. Only ever shrinks.
STILL_TO_MOVE = {
    "dotmac-document-rendering/src/dotmac_document_rendering/address_transport.py": (
        "fetches remote images while rendering"
    ),
}


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


def _is_network(name: str) -> bool:
    return any(name == lib or name.startswith(lib + ".") for lib in NETWORK)


def _reaches_out(path: Path) -> bool:
    if any(_is_network(item) for item in _imports(path)):
        return True
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "socket"
        and node.func.attr in SOCKET_CALLS
        for node in ast.walk(ast.parse(path.read_text()))
    )


def _offending() -> set[str]:
    found: set[str] = set()
    for package in sorted((ROOT / "packages").iterdir()):
        name = package.name
        if name == "dotmac-integration" or name.startswith("dotmac-connector-"):
            continue
        if name in BESIDE_THE_APP:
            continue
        for path in (package / "src").rglob("*.py"):
            if _reaches_out(path):
                found.add(path.relative_to(ROOT / "packages").as_posix())
    return found


def test_only_the_integrator_and_connectors_open_connections() -> None:
    offending = _offending() - set(STILL_TO_MOVE)

    assert not offending, f"these open their own connections: {sorted(offending)}"


def test_the_still_to_move_list_only_shrinks() -> None:
    assert set(STILL_TO_MOVE) <= _offending()
