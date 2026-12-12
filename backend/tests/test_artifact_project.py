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
