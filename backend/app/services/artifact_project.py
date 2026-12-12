"""The React artifact project format: what an agent may submit, checked before build.

Slice 1 of issue #411 (see `docs/design/artifact-react-apps.md`). This module
only validates a submitted file map; it does not build or serve anything. The
rules are the supply-chain boundary for the future builder: dependencies are
the template's, pinned and preinstalled, so a project brings source only -
no `package.json`, no URLs, no imports outside the template allowlist.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass

TEMPLATE = "react-shadcn@1"
"""The only project template slice 1 knows."""

MAX_FILES = 64
MAX_TOTAL_BYTES = 512 * 1024
MAX_FILE_BYTES = 128 * 1024

ALLOWED_IMPORTS = frozenset(
    {
        "react",
        "react-dom",
        "react-dom/client",
        "lucide-react",
        "class-variance-authority",
        "clsx",
        "tailwind-merge",
    }
)
"""Bare imports a project may use; Radix primitives join by prefix below."""

ALLOWED_IMPORT_PREFIXES = ("@radix-ui/",)
"""Pinned shadcn dependencies the template preinstalls."""

_ENTRY = "src/App.tsx"
_MANIFEST = "artifact.json"
_PATH = re.compile(r"^src/[A-Za-z0-9][A-Za-z0-9/_.-]*\.(?:ts|tsx|css)$")
_IMPORT = re.compile(
    r"""(?:^|\n)\s*(?:import|export)\s+(?:[^'"]*?\s+from\s+)?['"]([^'"]+)['"]"""
    r"""|import\s*\(\s*['"]([^'"]+)['"]\s*\)"""
    r"""|require\s*\(\s*['"]([^'"]+)['"]\s*\)"""
)


@dataclass(frozen=True)
class ProjectProblem:
    """One reason a project cannot build, in words the model can act on."""

    message: str
    path: str | None = None


def _imports(source: str) -> list[str]:
    found: list[str] = []
    for match in _IMPORT.finditer(source):
        found.append(next(group for group in match.groups() if group))
    return found


def _import_allowed(specifier: str) -> bool:
    if specifier.startswith(("./", "../")):
        return True  # the builder resolves relative imports inside the project only
    if specifier in ALLOWED_IMPORTS:
        return True
    return specifier.startswith(ALLOWED_IMPORT_PREFIXES)


def validate_project(files: Mapping[str, str]) -> list[ProjectProblem]:
    """Every reason `files` is not a buildable artifact project, or `[]`.

    Checked: the entry and manifest exist; paths stay under `src/` with
    source extensions; file count and sizes are bounded; every import is
    relative or on the template allowlist. Relative imports that escape
    `src/` are refused by the path rule on their target being absent - the
    builder resolves only inside the project.
    """
    problems: list[ProjectProblem] = []
    if _ENTRY not in files:
        problems.append(
            ProjectProblem(f"Missing `{_ENTRY}`, the entry that default-exports the app.")
        )
    if _MANIFEST not in files:
        problems.append(
            ProjectProblem(f'Missing `{_MANIFEST}` with a title and "template": "{TEMPLATE}".')
        )
    if len(files) > MAX_FILES:
        problems.append(ProjectProblem(f"{len(files)} files; at most {MAX_FILES} are allowed."))
    total = 0
    for path in sorted(files):
        source = files[path]
        size = len(source.encode("utf-8"))
        total += size
        if path != _MANIFEST and not _PATH.match(path):
            problems.append(
                ProjectProblem(
                    "Only `src/**/*.ts`, `src/**/*.tsx`, `src/**/*.css` and "
                    f"`{_MANIFEST}` may be submitted; dependencies come from the template.",
                    path,
                )
            )
            continue
        if size > MAX_FILE_BYTES:
            problems.append(ProjectProblem(f"{size} bytes; at most {MAX_FILE_BYTES} per file.", path))
        if path.endswith((".ts", ".tsx")):
            for specifier in _imports(source):
                if not _import_allowed(specifier):
                    allowed = ", ".join(sorted(ALLOWED_IMPORTS))
                    problems.append(
                        ProjectProblem(
                            f"Import `{specifier}` is not in the template. Use a relative "
                            f"import, a component under `src/components/ui/`, or one of: "
                            f"{allowed}, `@radix-ui/*`.",
                            path,
                        )
                    )
    if total > MAX_TOTAL_BYTES:
        problems.append(
            ProjectProblem(f"{total} bytes in total; at most {MAX_TOTAL_BYTES} are allowed.")
        )
    return problems
