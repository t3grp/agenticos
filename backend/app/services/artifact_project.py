"""The React artifact project format: what an agent may submit, checked before build.

Slice 1 of issue #411 (see `docs/design/artifact-react-apps.md`). This module
only validates a submitted file map; it does not build or serve anything. The
rules are the supply-chain boundary for the future builder: dependencies are
the template's, pinned and preinstalled, so a project brings source only -
no `package.json`, no URLs, no imports outside the template allowlist.
"""

import json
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
_CSS_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_STYLE_TAG = re.compile(r"<style[\s>]")
_STYLE_PROP = re.compile(r"style=\{\{([^}]*)\}\}")
_STYLE_KEY = re.compile(r"(?:^|,)\s*(?:'([^']+)'|\"([^\"]+)\"|([A-Za-z_$][\w$]*))\s*:")
_RUNTIME_STYLE_KEYS = frozenset(
    {"width", "height", "left", "top", "right", "bottom", "transform", "opacity", "animationDelay"}
)
"""Inline style keys for values computed at run time; look belongs to utilities."""

_ALLOWED_CSS_BLOCKS = frozenset(
    {
        ":root",
        "@media (prefers-color-scheme: dark)",
        "@theme inline",
        "body",
        "@media (prefers-reduced-motion: reduce)",
    }
)
"""The template baseline `src/index.css` may contain; anything else is custom CSS."""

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


def _brand_exception(files: Mapping[str, str]) -> bool:
    """A supplied brand, declared in the manifest, may bring its own CSS."""
    try:
        manifest = json.loads(files.get(_MANIFEST, ""))
    except (json.JSONDecodeError, TypeError):
        return False
    return isinstance(manifest, dict) and manifest.get("brand") is True


def _css_problems(path: str, source: str) -> list[ProjectProblem]:
    """Custom CSS in the React path, refused at publish (slice 4, #411).

    The baseline is the template `src/index.css`: the Tailwind import, theme
    tokens, body colours and the reduced-motion guard. Layout and look come
    from Tailwind utilities and components, so a selector of one's own is
    off-standard unless the manifest declares a supplied brand.
    """
    if path != "src/index.css":
        return [
            ProjectProblem(
                "Custom CSS files are not part of the React standard. Style with "
                "Tailwind utilities and components, keep tokens in `src/index.css`, "
                'or declare a supplied brand with `"brand": true` in `artifact.json`.',
                path,
            )
        ]
    problems: list[ProjectProblem] = []
    text = _CSS_COMMENT.sub("", source)
    index = 0
    while index < len(text):
        while index < len(text) and text[index].isspace():
            index += 1
        if index >= len(text):
            break
        if text.startswith('@import "tailwindcss";', index):
            index += len('@import "tailwindcss";')
            continue
        brace = text.find("{", index)
        if brace == -1:
            problems.append(
                ProjectProblem("Custom CSS is not part of the React standard.", path)
            )
            break
        selector = " ".join(text[index:brace].split())
        depth = 0
        end = brace
        while end < len(text):
            if text[end] == "{":
                depth += 1
            elif text[end] == "}":
                depth -= 1
                if depth == 0:
                    break
            end += 1
        body = text[brace + 1 : end]
        if selector not in _ALLOWED_CSS_BLOCKS:
            problems.append(
                ProjectProblem(
                    f"Custom CSS selector `{selector}` is not part of the React "
                    "standard. Use Tailwind utilities and components, or declare a "
                    'supplied brand with `"brand": true` in `artifact.json`.',
                    path,
                )
            )
        elif selector in (":root", "@theme inline") or "prefers-color-scheme" in selector:
            inner = body
            if "prefers-color-scheme" in selector:
                inner = inner.replace(":root", "", 1).strip().strip("{}")
            for declaration in inner.split(";"):
                declaration = declaration.strip()
                if declaration and not declaration.startswith("--"):
                    problems.append(
                        ProjectProblem(
                            "Only theme tokens (`--*`) may be set in `src/index.css`; "
                            f"`{declaration.split(':')[0].strip()}` is custom CSS.",
                            path,
                        )
                    )
        index = end + 1
    return problems


def _tsx_style_problems(path: str, source: str) -> list[ProjectProblem]:
    problems: list[ProjectProblem] = []
    if _STYLE_TAG.search(source):
        problems.append(
            ProjectProblem(
                "A `<style>` block is custom CSS and is refused in the React path. "
                "Use Tailwind utilities and components, or declare a supplied brand "
                'with `"brand": true` in `artifact.json`.',
                path,
            )
        )
    for match in _STYLE_PROP.finditer(source):
        for key_match in _STYLE_KEY.finditer(match.group(1)):
            key = next(group for group in key_match.groups() if group)
            if key not in _RUNTIME_STYLE_KEYS and not key.startswith("--"):
                problems.append(
                    ProjectProblem(
                        f"Inline style `{key}` sets the look, not a run-time value. "
                        "Use Tailwind utilities, or declare a supplied brand with "
                        '`"brand": true` in `artifact.json`.',
                        path,
                    )
                )
    return problems


def validate_project(files: Mapping[str, str]) -> list[ProjectProblem]:
    """Every reason `files` is not a buildable artifact project, or `[]`.

    Checked: the entry and manifest exist; paths stay under `src/` with
    source extensions; file count and sizes are bounded; every import is
    relative or on the template allowlist; and the React standard holds -
    no custom CSS (extra stylesheets, own selectors, `<style>`, look-setting
    inline style) unless the manifest declares a supplied brand. Relative
    imports that escape
    `src/` are refused by the path rule on their target being absent - the
    builder resolves only inside the project.
    """
    problems: list[ProjectProblem] = []
    brand = _brand_exception(files)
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
        if path.endswith(".css") and not brand:
            problems.extend(_css_problems(path, source))
        if path.endswith((".ts", ".tsx")):
            if not brand:
                problems.extend(_tsx_style_problems(path, source))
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
