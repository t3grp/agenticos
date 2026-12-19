"""Named principals are built in one place: `app/services/authz/` (authz plan, M1).

The constructors moved into `PrincipalService` were deleted, not wrapped: two names
for one rule is how a fix lands in one copy and not the other (#640). This fails on
a function or method that brings an old name back anywhere under `app/`, and on a
second class or module defining `PrincipalService`.

The one exception is `FORK_SHIMS` below: fork-only call sites that upstream does
not have still read the old names, so the sync keeps those four definitions. Each
is pinned to its exact file — the same name defined anywhere else still fails —
and an entry whose shim disappears fails as stale, so the list can only shrink.
"""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
AUTHZ = APP / "services" / "authz"
MOVED = {
    "member_context",
    "decider_context",
    "acting_member",
    "publisher_context",
    "agent_context",
    "job_context",
    "_creator_context",
}

# (path relative to backend/, name) -> why the fork keeps this definition.
FORK_SHIMS = {
    ("app/services/access.py", "member_context"): (
        "Fork-only callers (browser credentials/teaching, rooms, notifications, "
        "artifacts, network targets) import this name; it only delegates to "
        "PrincipalService.for_member and holds no rule of its own."
    ),
    ("app/services/access.py", "decider_context"): (
        "The fork's mcp_connection continuation path imports this name; it only "
        "delegates to PrincipalService.for_continuation."
    ),
    ("app/services/access.py", "acting_member"): (
        "Fork room and agent-message callers pass a run's text identifiers; it "
        "parses the UUID and delegates through member_context to "
        "PrincipalService.for_member."
    ),
    ("app/services/api_key.py", "job_context"): (
        "Fork coding-account-usage refresh rebuilds a queued job's authority "
        "under this name (key branch via ApiKeyService/PrincipalService, "
        "membership branch hand-built and allowlisted in "
        "docs/plans/authz/m6/construction_allowlist.yaml)."
    ),
}


def _definitions() -> list[tuple[Path, ast.AST]]:
    found = []
    for path in APP.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                found.append((path, node))
    return found


def test_no_moved_constructor_is_defined_again() -> None:
    again = {
        (str(path.relative_to(APP.parent)), node.name)
        for path, node in _definitions()
        if not isinstance(node, ast.ClassDef) and node.name in MOVED
    }

    unexpected = sorted(again - FORK_SHIMS.keys())
    stale = sorted(FORK_SHIMS.keys() - again)
    assert not unexpected, f"moved constructors defined again outside the fork shims: {unexpected}"
    assert not stale, f"fork-shim entries with no definition left; drop them: {stale}"


def test_principal_service_is_defined_only_in_the_authz_package() -> None:
    homes = [
        path
        for path, node in _definitions()
        if isinstance(node, ast.ClassDef) and node.name == "PrincipalService"
    ]

    assert homes == [AUTHZ / "principals.py"]
