"""Build a React artifact project into one HTML document (issue #411, slice 2).

The builder is the new attack surface the design calls out
(`docs/design/artifact-react-apps.md`): untrusted TSX is parsed and bundled,
never executed. The boundaries, in order:

- The slice 1 validator (`artifact_project.validate_project`) runs first:
  file count/size bounds, `src/`-only paths, and the import allowlist. This
  module adds the checks a regex validator cannot: relative imports must
  resolve to a submitted file inside `src/` (no traversal into the template
  `node_modules` or the host), CSS may only `@import "tailwindcss"` or a
  relative file, and no CSS `url()` may name a network address.
- Dependencies are the template's, pinned exactly in `TEMPLATE_DEPS` and
  preinstalled outside the project (`integrations/artifact-builder/`). The
  project brings no `package.json`, no install step runs, and no build
  plugin is loaded from the project. A template directory whose
  `package.json` does not match the pins is refused, not repaired.
- Bun and the Tailwind v4 CLI run through a trusted Python launcher with a
  scrubbed environment (no tokens or secrets are inherited), a wall-clock
  timeout, CPU/memory/file-size rlimits, and a fresh temp directory for build
  output. Filesystem access is not OS-confined. The launcher installs a
  fail-closed Linux seccomp filter before exec: it denies socket creation,
  connect/send, io_uring, and cross-process descriptor syscalls. Unsupported
  architectures or filter setup failures refuse the build. The API/worker
  network namespace and filesystem view remain shared, so this syscall filter
  is defense in depth rather than a complete egress boundary or sandbox.
  `--reject-unresolved` makes a dynamic import the bundler cannot resolve a
  build error instead of a runtime fetch.
- Nothing here installs, fetches, or resolves a URL: off-allowlist and URL
  imports are refused before any subprocess starts.

Output is one HTML document with inlined CSS and JS, so the existing
artifact content route and CSP can serve it unchanged in slice 3. Results
are cached by hash of (source files, template, builder version, dependency
pins); a failed build is never cached. Build failures return structured
errors (code, message, path, line, column) for the model to act on, and
nothing is published on failure. This module does not serve anything.
"""

import asyncio
import hashlib
import html as html_lib
import json
import os
import re
import shutil
import signal
import sys
import tempfile
import time
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from app.core.config import settings
from app.services.artifact_project import TEMPLATE, validate_project

BUILDER_VERSION = "2"
"""Bump when build behaviour changes; part of every cache key."""

TEMPLATE_DEPS: dict[str, str] = {
    "@radix-ui/react-alert-dialog": "1.1.23",
    "@radix-ui/react-avatar": "1.2.6",
    "@radix-ui/react-checkbox": "1.3.11",
    "@radix-ui/react-context-menu": "2.3.7",
    "@radix-ui/react-dialog": "1.1.23",
    "@radix-ui/react-dropdown-menu": "2.1.24",
    "@radix-ui/react-popover": "1.1.23",
    "@radix-ui/react-progress": "1.1.16",
    "@radix-ui/react-select": "2.3.7",
    "@radix-ui/react-separator": "1.1.15",
    "@radix-ui/react-slot": "1.3.3",
    "@radix-ui/react-switch": "1.3.7",
    "@radix-ui/react-tabs": "1.1.21",
    "@radix-ui/react-tooltip": "1.2.16",
    "@tailwindcss/cli": "4.3.3",
    "class-variance-authority": "0.7.1",
    "clsx": "2.1.1",
    "lucide-react": "1.46.0",
    "react": "19.3.0",
    "react-dom": "19.3.0",
    "tailwind-merge": "3.7.0",
    "tailwindcss": "4.3.3",
}
"""Exact template dependency pins; mirrors integrations/artifact-builder."""

MAX_OUTPUT_BYTES = 2 * 1024 * 1024
"""Ceiling for the built HTML. React alone is ~254 KB minified."""

_CACHE_MAX_ENTRIES = 32
_CACHE_MAX_BYTES = 64 * 1024 * 1024
_STDERR_LIMIT = 64 * 1024
_LAUNCHER_RESTRICTIONS_ERROR = "builder process restrictions unavailable"
_LAUNCHER_RESTRICTIONS_EXIT_CODE = -2
_LAUNCHER_SETUP_EXIT_CODE = 125
_LAUNCHER_SPAWN_ERROR = "builder launcher could not start"
_LAUNCHER_SPAWN_EXIT_CODE = -3

_ENTRY = """import { createRoot } from "react-dom/client";
import App from "./src/App";

const el = document.getElementById("root");
if (el) createRoot(el).render(<App />);
"""

_IMPORT = re.compile(
    r"""(?:^|\n)\s*(?:import|export)\s+(?:[^'"]*?\s+from\s+)?['"]([^'"]+)['"]"""
    r"""|import\s*\(\s*['"]([^'"]+)['"]\s*\)"""
    r"""|require\s*\(\s*['"]([^'"]+)['"]\s*\)"""
)
_CSS_IMPORT = re.compile(r"""@import\s+(?:url\(\s*)?['"]([^'"]+)['"]""")
_CSS_URL = re.compile(r"""url\(\s*['"]?([^'")]+)['"]?\s*\)""")
_BUN_ERROR = re.compile(r"^error: (.+)$", re.MULTILINE)
_BUN_AT = re.compile(r"^\s+at (.+):(\d+):(\d+)$", re.MULTILINE)


@dataclass(frozen=True)
class BuildError:
    """One reason a project did not build, in words the model can act on."""

    code: str
    message: str
    path: str | None = None
    line: int | None = None
    column: int | None = None


@dataclass(frozen=True)
class BuildResult:
    """A built document, or the structured errors that refused it."""

    ok: bool
    html: str | None = None
    errors: tuple[BuildError, ...] = ()
    cache_key: str = ""
    cached: bool = False
    duration_ms: int = 0
    js_bytes: int = 0
    css_bytes: int = 0


@dataclass
class _Cache:
    entries: OrderedDict[str, BuildResult] = field(default_factory=OrderedDict)
    total_bytes: int = 0

    def get(self, key: str) -> BuildResult | None:
        result = self.entries.get(key)
        if result is not None:
            self.entries.move_to_end(key)
        return result

    def put(self, key: str, result: BuildResult) -> None:
        size = len((result.html or "").encode("utf-8"))
        if size > _CACHE_MAX_BYTES:
            return
        previous = self.entries.pop(key, None)
        if previous is not None:
            self.total_bytes -= len((previous.html or "").encode("utf-8"))
        self.entries[key] = result
        self.total_bytes += size
        while len(self.entries) > _CACHE_MAX_ENTRIES or self.total_bytes > _CACHE_MAX_BYTES:
            _, evicted = self.entries.popitem(last=False)
            self.total_bytes -= len((evicted.html or "").encode("utf-8"))


_cache = _Cache()


def cache_key(files: Mapping[str, str]) -> str:
    """Hash of source, template, builder version and dependency pins."""
    digest = hashlib.sha256()
    digest.update(f"builder={BUILDER_VERSION}\ntemplate={TEMPLATE}\n".encode())
    for name, version in sorted(TEMPLATE_DEPS.items()):
        digest.update(f"dep {name}@{version}\n".encode())
    for path in sorted(files):
        digest.update(path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(files[path].encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def _resolve_relative(importer: str, specifier: str, files: Mapping[str, str]) -> str | None:
    """The submitted file a relative import names, or None if it escapes."""
    base = PurePosixPath(importer).parent
    parts: list[str] = []
    for part in (base / specifier).parts:
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(part)
    target = "/".join(parts)
    if not target.startswith("src/"):
        return None
    for candidate in (
        target,
        f"{target}.tsx",
        f"{target}.ts",
        f"{target}.css",
        f"{target}/index.tsx",
        f"{target}/index.ts",
    ):
        if candidate in files:
            return candidate
    return None


def _preflight(files: Mapping[str, str]) -> tuple[str, list[BuildError]]:
    """Manifest, traversal and CSS checks the slice 1 validator cannot do."""
    errors: list[BuildError] = []
    title = "Untitled app"
    try:
        manifest = json.loads(files.get("artifact.json", ""))
    except json.JSONDecodeError, TypeError:
        manifest = None
    if not isinstance(manifest, dict):
        errors.append(
            BuildError("validation", "`artifact.json` must be a JSON object.", "artifact.json")
        )
    else:
        if manifest.get("template") != TEMPLATE:
            errors.append(
                BuildError(
                    "validation",
                    f'`artifact.json` template must be "{TEMPLATE}".',
                    "artifact.json",
                )
            )
        raw_title = manifest.get("title")
        if isinstance(raw_title, str) and raw_title.strip():
            title = raw_title.strip()[:200]
    for path in sorted(files):
        source = files[path]
        if path.endswith((".ts", ".tsx")):
            for match in _IMPORT.finditer(source):
                specifier = next(group for group in match.groups() if group)
                if not specifier.startswith(("./", "../")):
                    continue  # bare imports are the validator's allowlist job
                if specifier.endswith(".css"):
                    errors.append(
                        BuildError(
                            "validation",
                            "Import CSS only through `src/index.css`, not from a component.",
                            path,
                        )
                    )
                elif _resolve_relative(path, specifier, files) is None:
                    errors.append(
                        BuildError(
                            "validation",
                            f"Import `{specifier}` does not resolve to a file inside `src/`. "
                            "Relative imports may only name submitted project files.",
                            path,
                        )
                    )
        elif path.endswith(".css"):
            for specifier in _CSS_IMPORT.findall(source):
                if specifier == "tailwindcss":
                    continue
                if specifier.startswith(("./", "../")) and _resolve_relative(
                    path, specifier, files
                ):
                    continue
                errors.append(
                    BuildError(
                        "validation",
                        f'CSS `@import "{specifier}"` is not allowed. Use '
                        '`@import "tailwindcss";` or a relative project file.',
                        path,
                    )
                )
            for url in _CSS_URL.findall(source):
                if not url.startswith(("data:", "#")):
                    errors.append(
                        BuildError(
                            "validation",
                            "CSS `url()` may only name a `data:` URI; network assets are not fetched.",
                            path,
                        )
                    )
    return title, errors


def _template_problem(template_dir: Path | None) -> str | None:
    """Why the pinned template is unusable, or None when it matches the pins."""
    if template_dir is None:
        return "ARTIFACT_BUILDER_TEMPLATE_DIR is not set."
    manifest_path = template_dir / "package.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except OSError, json.JSONDecodeError:
        return "The builder template has no readable package.json."
    if manifest.get("dependencies") != TEMPLATE_DEPS:
        return "The builder template dependencies do not match the pinned set."
    if not (template_dir / "node_modules" / "react").is_dir():
        return "The builder template dependencies are not installed."
    if not (
        template_dir / "node_modules" / "@tailwindcss" / "cli" / "dist" / "index.mjs"
    ).is_file():
        return "The builder template has no Tailwind CLI."
    return None


async def _run(argv: list[str], cwd: Path, timeout: float, max_output: int) -> tuple[int, str]:
    """Run one tool through the trusted filter launcher; return (code, stderr)."""
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(cwd / ".home"),
        "TMPDIR": str(cwd),
        "LANG": "C.UTF-8",
        "NODE_ENV": "production",
        "NO_COLOR": "1",
    }
    cpu = max(1, int(timeout) + 1)
    launcher = Path(__file__).with_name("_artifact_builder_launcher.py").resolve()
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-S",
            str(launcher),
            str(cpu),
            str(max_output),
            str(_LAUNCHER_SETUP_EXIT_CODE),
            _LAUNCHER_RESTRICTIONS_ERROR,
            "--",
            *argv,
            cwd=str(cwd),
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            close_fds=True,
            start_new_session=True,
        )
    except OSError:
        return _LAUNCHER_SPAWN_EXIT_CODE, _LAUNCHER_SPAWN_ERROR
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError, PermissionError:
            proc.kill()
        await proc.wait()
        return -1, "timeout"
    stderr_text = stderr.decode("utf-8", "replace")[:_STDERR_LIMIT]
    if (
        proc.returncode == _LAUNCHER_SETUP_EXIT_CODE
        and stderr_text.strip() == _LAUNCHER_RESTRICTIONS_ERROR
    ):
        return _LAUNCHER_RESTRICTIONS_EXIT_CODE, _LAUNCHER_RESTRICTIONS_ERROR
    return proc.returncode or 0, stderr_text


def _tool_errors(tool: str, stderr: str, workdir: Path) -> list[BuildError]:
    """Bun/Tailwind stderr as structured errors, paths made project-relative."""
    if stderr == _LAUNCHER_RESTRICTIONS_ERROR:
        return [
            BuildError(
                "builder_misconfigured",
                "The artifact builder could not install its Linux process restrictions.",
            )
        ]
    if stderr == _LAUNCHER_SPAWN_ERROR:
        return [
            BuildError("builder_misconfigured", "The artifact builder launcher could not start.")
        ]
    if stderr == "timeout":
        return [BuildError("timeout", f"The {tool} build step timed out.")]
    messages = _BUN_ERROR.findall(stderr)
    locations = _BUN_AT.findall(stderr)
    errors: list[BuildError] = []
    for index, message in enumerate(messages[:10]):
        path = line = column = None
        if index < len(locations):
            raw_path, raw_line, raw_column = locations[index]
            try:
                path = str(Path(raw_path).resolve().relative_to(workdir.resolve()))
            except ValueError:
                path = None
            line, column = int(raw_line), int(raw_column)
        errors.append(BuildError("build", message.strip(), path, line, column))
    if not errors:
        cleaned = stderr.replace(str(workdir), "").strip().splitlines()
        detail = cleaned[-1][:300] if cleaned else f"{tool} failed without a message."
        errors.append(BuildError("build", f"{tool}: {detail}"))
    return errors


def _document(title: str, css: str, js: str) -> str:
    # A literal </script> or </style> inside the bundle would close the tag
    # early; the escaped form is inert in JS strings and CSS alike.
    safe_js = js.replace("</script", "<\\/script")
    safe_css = css.replace("</style", "<\\/style")
    return (
        "<!doctype html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{html_lib.escape(title)}</title>\n"
        f"<style>{safe_css}</style>\n</head>\n<body>\n"
        '<div id="root"></div>\n'
        f"<script>{safe_js}</script>\n</body>\n</html>\n"
    )


async def build_project(
    files: Mapping[str, str],
    *,
    enabled: bool | None = None,
    bun_path: str | None = None,
    template_dir: Path | None = None,
    timeout_seconds: float | None = None,
    max_output_bytes: int = MAX_OUTPUT_BYTES,
) -> BuildResult:
    """Build `files` into one HTML document, or return structured errors.

    Flagged off by default (`ARTIFACT_REACT_BUILDER_ENABLED`); the keyword
    arguments exist so tests and the slice 3 publish path can inject the
    deployment's settings without reaching into globals.
    """
    started = time.monotonic()
    key = cache_key(files)

    def done(result: BuildResult) -> BuildResult:
        return BuildResult(
            ok=result.ok,
            html=result.html,
            errors=result.errors,
            cache_key=key,
            cached=result.cached,
            duration_ms=int((time.monotonic() - started) * 1000),
            js_bytes=result.js_bytes,
            css_bytes=result.css_bytes,
        )

    if enabled is None:
        enabled = settings.ARTIFACT_REACT_BUILDER_ENABLED
    if not enabled:
        return done(
            BuildResult(
                ok=False,
                errors=(
                    BuildError(
                        "builder_disabled",
                        "The React artifact builder is not enabled on this deployment.",
                    ),
                ),
            )
        )
    problems = validate_project(files)
    if problems:
        return done(
            BuildResult(
                ok=False,
                errors=tuple(
                    BuildError("validation", problem.message, problem.path) for problem in problems
                ),
            )
        )
    title, errors = _preflight(files)
    if errors:
        return done(BuildResult(ok=False, errors=tuple(errors)))
    if template_dir is None and settings.ARTIFACT_BUILDER_TEMPLATE_DIR:
        template_dir = Path(settings.ARTIFACT_BUILDER_TEMPLATE_DIR)
    problem = _template_problem(template_dir)
    if problem is not None or template_dir is None:
        return done(
            BuildResult(ok=False, errors=(BuildError("builder_misconfigured", problem or ""),))
        )
    hit = _cache.get(key)
    if hit is not None:
        return done(
            BuildResult(
                ok=True,
                html=hit.html,
                cached=True,
                js_bytes=hit.js_bytes,
                css_bytes=hit.css_bytes,
            )
        )
    bun = bun_path or settings.ARTIFACT_BUILDER_BUN_PATH
    if shutil.which(bun) is None and not Path(bun).is_file():
        return done(
            BuildResult(
                ok=False,
                errors=(
                    BuildError(
                        "builder_misconfigured",
                        "The builder runtime (bun) was not found.",
                    ),
                ),
            )
        )
    timeout = timeout_seconds or settings.ARTIFACT_BUILDER_TIMEOUT_SECONDS

    with tempfile.TemporaryDirectory(prefix="artifact-build-") as raw_workdir:
        workdir = Path(raw_workdir)
        for path, source in files.items():
            if path == "artifact.json":
                continue
            target = (workdir / path).resolve()
            if not target.is_relative_to(workdir.resolve()):
                return done(
                    BuildResult(
                        ok=False,
                        errors=(
                            BuildError(
                                "validation",
                                f"Path `{path}` escapes the project.",
                                path,
                            ),
                        ),
                    )
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source, encoding="utf-8")
        (workdir / "main.tsx").write_text(_ENTRY, encoding="utf-8")
        # Tailwind's automatic content detection respects .gitignore; keep
        # it scanning the submitted source only, never the template
        # symlink, the tool cache under HOME, or build outputs.
        (workdir / ".gitignore").write_text(
            "node_modules\n.home\nout.js\nout.css\n", encoding="utf-8"
        )
        (workdir / ".home").mkdir()
        if "src/index.css" not in files:
            (workdir / "src" / "index.css").write_text('@import "tailwindcss";\n', encoding="utf-8")
        # Read-only in deployment; the symlink only lets the bundler resolve
        # the pinned template packages. Relative imports cannot reach it:
        # _preflight refuses anything resolving outside src/.
        (workdir / "node_modules").symlink_to(
            (template_dir / "node_modules").resolve(), target_is_directory=True
        )
        # CSS first: Tailwind scans the workdir for class candidates, and
        # scanning the finished JS bundle would inflate the stylesheet
        # with utilities named only inside bundle strings.
        tailwind_cli = template_dir / "node_modules" / "@tailwindcss" / "cli" / "dist" / "index.mjs"
        code, stderr = await _run(
            [bun, str(tailwind_cli), "-i", "src/index.css", "-o", "out.css", "--minify"],
            workdir,
            timeout,
            max_output_bytes,
        )
        if code != 0:
            return done(
                BuildResult(ok=False, errors=tuple(_tool_errors("tailwind", stderr, workdir)))
            )
        remaining = timeout - (time.monotonic() - started)
        if remaining <= 0:
            return done(
                BuildResult(
                    ok=False,
                    errors=(
                        BuildError(
                            "timeout",
                            "The build timed out.",
                        ),
                    ),
                )
            )
        code, stderr = await _run(
            [
                bun,
                "build",
                "main.tsx",
                "--minify",
                "--target=browser",
                "--format=iife",
                "--reject-unresolved",
                "--define",
                'process.env.NODE_ENV="production"',
                "--outfile=out.js",
            ],
            workdir,
            remaining,
            max_output_bytes,
        )
        if code != 0:
            return done(BuildResult(ok=False, errors=tuple(_tool_errors("bun", stderr, workdir))))
        try:
            js = (workdir / "out.js").read_text(encoding="utf-8")
            css = (workdir / "out.css").read_text(encoding="utf-8")
        except OSError:
            return done(
                BuildResult(
                    ok=False,
                    errors=(
                        BuildError(
                            "build",
                            "The builder produced no output.",
                        ),
                    ),
                )
            )
    document = _document(title, css, js)
    if len(document.encode("utf-8")) > max_output_bytes:
        return done(
            BuildResult(
                ok=False,
                errors=(
                    BuildError(
                        "output_too_large",
                        f"The built document exceeds {max_output_bytes} bytes. "
                        "Reduce component or dependency weight.",
                    ),
                ),
            )
        )
    result = BuildResult(
        ok=True,
        html=document,
        js_bytes=len(js.encode("utf-8")),
        css_bytes=len(css.encode("utf-8")),
    )
    _cache.put(key, result)
    return done(result)
