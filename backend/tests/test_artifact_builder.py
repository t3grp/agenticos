"""The React artifact builder (issue #411, slice 2).

Unit tests cover the gates that run before any subprocess: the flag, the
validator, traversal and CSS preflight, template pins and the cache key.
The end-to-end build runs only where a template is installed
(`ARTIFACT_BUILDER_TEMPLATE_DIR`, or `integrations/artifact-builder/` with
`node_modules` present) and bun is on PATH.
"""

import os
import shutil
from pathlib import Path

import pytest

from app.services.artifact_builder import TEMPLATE_DEPS, build_project, cache_key

pytestmark = pytest.mark.anyio

GOOD = {
    "artifact.json": '{"title": "Tickets", "template": "react-shadcn@1"}',
    "src/App.tsx": 'import { useState } from "react";\n'
    "export default function App() { const [n] = useState(0); "
    'return <main className="p-6">{n}</main>; }',
    "src/index.css": '@import "tailwindcss";',
}


def _template_dir() -> Path | None:
    configured = os.environ.get("ARTIFACT_BUILDER_TEMPLATE_DIR")
    candidates = [Path(configured)] if configured else []
    candidates.append(Path(__file__).parents[2] / "integrations" / "artifact-builder")
    for candidate in candidates:
        if (candidate / "node_modules" / "react").is_dir():
            return candidate
    return None


async def test_builder_is_off_by_default() -> None:
    result = await build_project(GOOD)
    assert not result.ok
    assert result.errors[0].code == "builder_disabled"


async def test_off_allowlist_import_is_rejected_before_build() -> None:
    files = dict(GOOD)
    files["src/App.tsx"] = 'import axios from "axios";\nexport default function App() {}'
    result = await build_project(files, enabled=True)
    assert not result.ok
    assert result.errors[0].code == "validation"
    assert "axios" in result.errors[0].message


async def test_relative_import_cannot_escape_src() -> None:
    files = dict(GOOD)
    files["src/App.tsx"] = (
        'import x from "../../node_modules/react/index.js";\n'
        "export default function App() { return null; }"
    )
    result = await build_project(files, enabled=True)
    assert not result.ok
    assert any("does not resolve" in error.message for error in result.errors)


async def test_css_network_imports_and_urls_are_rejected() -> None:
    for css in ('@import "https://example.com/x.css";', "body { background: url(https://example.com/x.png); }"):
        files = dict(GOOD)
        files["src/index.css"] = css
        result = await build_project(files, enabled=True)
        assert not result.ok, css
        assert result.errors[0].path == "src/index.css"


async def test_wrong_template_manifest_is_rejected() -> None:
    files = dict(GOOD)
    files["artifact.json"] = '{"title": "x", "template": "other@9"}'
    result = await build_project(files, enabled=True)
    assert not result.ok
    assert any("template" in error.message for error in result.errors)


async def test_missing_template_is_a_configuration_error_not_a_build() -> None:
    result = await build_project(GOOD, enabled=True, template_dir=Path("/nonexistent"))
    assert not result.ok
    assert result.errors[0].code == "builder_misconfigured"


def test_template_pins_match_the_integrations_manifest() -> None:
    import json

    manifest = Path(__file__).parents[2] / "integrations" / "artifact-builder" / "package.json"
    assert json.loads(manifest.read_text())["dependencies"] == TEMPLATE_DEPS


def test_cache_key_covers_source_and_is_stable() -> None:
    assert cache_key(GOOD) == cache_key(dict(GOOD))
    changed = dict(GOOD)
    changed["src/App.tsx"] += "\n// changed"
    assert cache_key(changed) != cache_key(GOOD)


@pytest.mark.skipif(
    _template_dir() is None or shutil.which("bun") is None,
    reason="needs an installed builder template and bun",
)
async def test_builds_one_html_document_and_caches_it() -> None:
    template = _template_dir()
    result = await build_project(GOOD, enabled=True, template_dir=template)
    assert result.ok, result.errors
    assert result.html is not None
    assert "<title>Tickets</title>" in result.html
    assert ".p-6" in result.html  # Tailwind compiled the utility
    assert result.js_bytes > 100_000  # React is inlined, not external
    again = await build_project(GOOD, enabled=True, template_dir=template)
    assert again.ok and again.cached
    assert again.html == result.html


@pytest.mark.skipif(
    _template_dir() is None or shutil.which("bun") is None,
    reason="needs an installed builder template and bun",
)
async def test_syntax_error_returns_structured_location() -> None:
    files = dict(GOOD)
    files["src/App.tsx"] = "export default function App() { return <div>{oops</div>; }"
    result = await build_project(files, enabled=True, template_dir=_template_dir())
    assert not result.ok
    error = result.errors[0]
    assert error.code == "build"
    assert error.path == "src/App.tsx"
    assert error.line == 1
    assert error.column is not None and error.column > 1
