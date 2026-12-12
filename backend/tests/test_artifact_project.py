"""The React artifact project format (issue #411, slice 1)."""

from app.services.artifact_project import validate_project

GOOD = {
    "artifact.json": '{"title": "Tickets", "template": "react-shadcn@1"}',
    "src/App.tsx": 'import { Button } from "./components/ui/button";\n'
    'import { useState } from "react";\n'
    "export default function App() { return <Button>Go</Button>; }",
    "src/components/ui/button.tsx": 'import { cva } from "class-variance-authority";\n'
    "export function Button() { return null; }",
    "src/index.css": '@import "tailwindcss";',
}


def test_a_template_shaped_project_is_valid() -> None:
    assert validate_project(GOOD) == []


def test_missing_entry_and_manifest_are_named() -> None:
    messages = [problem.message for problem in validate_project({})]
    assert any("src/App.tsx" in message for message in messages)
    assert any("artifact.json" in message for message in messages)


def test_off_allowlist_imports_are_rejected_with_the_allowed_list() -> None:
    files = dict(GOOD)
    files["src/App.tsx"] = 'import axios from "axios";\nexport default function App() {}'
    problems = validate_project(files)
    assert len(problems) == 1
    assert "axios" in problems[0].message
    assert "react" in problems[0].message
    assert problems[0].path == "src/App.tsx"


def test_url_and_node_imports_are_rejected() -> None:
    for specifier in ("https://cdn.example.com/x.js", "node:fs"):
        files = dict(GOOD)
        files["src/App.tsx"] = f'import x from "{specifier}";\nexport default function App() {{}}'
        assert validate_project(files), specifier


def test_agent_package_json_and_paths_outside_src_are_rejected() -> None:
    files = dict(GOOD)
    files["package.json"] = "{}"
    files["../escape.tsx"] = "export {}"
    paths = {problem.path for problem in validate_project(files)}
    assert "package.json" in paths
    assert "../escape.tsx" in paths


def test_radix_primitives_are_allowed() -> None:
    files = dict(GOOD)
    files["src/App.tsx"] = (
        'import * as Dialog from "@radix-ui/react-dialog";\n'
        "export default function App() { return null; }"
    )
    assert validate_project(files) == []


def test_custom_css_is_refused_in_the_react_path() -> None:
    files = dict(GOOD)
    files["src/index.css"] = '@import "tailwindcss";\n.hero { color: red; }'
    problems = validate_project(files)
    assert any("Custom CSS selector `.hero`" in problem.message for problem in problems)


def test_an_extra_stylesheet_is_refused() -> None:
    files = dict(GOOD)
    files["src/extra.css"] = ".hero { color: red; }"
    problems = validate_project(files)
    assert any(problem.path == "src/extra.css" for problem in problems)


def test_style_blocks_and_look_setting_inline_style_are_refused() -> None:
    files = dict(GOOD)
    files["src/App.tsx"] = (
        "export default function App() { return ("
        '<div style={{ color: "red", width: "50%" }}><style>{".x{}"}</style></div>); }'
    )
    messages = [problem.message for problem in validate_project(files)]
    assert any("<style>" in message for message in messages)
    assert any("Inline style `color`" in message for message in messages)
    assert not any("Inline style `width`" in message for message in messages)


def test_a_declared_brand_may_bring_custom_css() -> None:
    files = dict(GOOD)
    files["artifact.json"] = '{"title": "T", "template": "react-shadcn@1", "brand": true}'
    files["src/index.css"] = '@import "tailwindcss";\n.hero { color: red; }'
    assert validate_project(files) == []


def test_template_baseline_css_is_valid() -> None:
    files = dict(GOOD)
    files["src/index.css"] = (
        '@import "tailwindcss";\n:root { --background: white; }\n'
        "@media (prefers-color-scheme: dark) { :root { --background: black; } }\n"
        "@theme inline { --color-background: var(--background); }\n"
        "body { background: var(--background); }\n"
        "@media (prefers-reduced-motion: reduce) { * { transition: none !important; } }"
    )
    assert validate_project(files) == []
