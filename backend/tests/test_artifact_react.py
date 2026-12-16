"""React artifact versions: the envelope, and serving from it (#411 slice 3).

The builder itself is covered in `test_artifact_builder.py`; here the build
is stubbed at that edge and what is proved is the publish/serve contract:
source and built HTML stored together, build failure yields errors and no
bytes, the built document is what renders, and HTML versions are untouched.
"""

import json
import uuid
from unittest.mock import AsyncMock, patch

import pytest

from app.db.models.artifact import ArtifactMediaType, ArtifactVersion
from app.services import artifact as artifacts
from app.services import artifact_react
from app.services.artifact_builder import BuildError, BuildResult

pytestmark = pytest.mark.anyio

FILES = {
    "artifact.json": '{"title": "Sales app", "template": "react-shadcn@1"}',
    "src/App.tsx": "export default function App() { return <main>Hi</main>; }",
    "src/index.css": '@import "tailwindcss";',
}
BUILT = '<!doctype html><html><body><div id="root">Hi</div></body></html>'


def _envelope() -> bytes:
    return json.dumps(
        {
            "format": artifact_react.ENVELOPE_FORMAT,
            "template": "react-shadcn@1",
            "files": FILES,
            "built_html": BUILT,
            "build": {"cache_key": "abc", "builder_version": "1", "js_bytes": 3, "css_bytes": 2},
        },
        sort_keys=True,
    ).encode()


class TestParseProject:
    def test_files_wrapper_and_bare_map_both_parse(self) -> None:
        assert artifact_react.parse_project(json.dumps({"files": FILES})) == FILES
        assert artifact_react.parse_project(json.dumps(FILES)) == FILES

    def test_round_trips_through_project_text(self) -> None:
        assert artifact_react.parse_project(artifact_react.project_text(FILES)) == FILES

    @pytest.mark.parametrize("text", ["not json", "[]", "{}", '{"files": {}}'])
    def test_a_bad_submission_says_how(self, text: str) -> None:
        with pytest.raises(ValueError, match=r"React project|source text"):
            artifact_react.parse_project(text)

    def test_a_file_without_source_text_is_a_type_error(self) -> None:
        with pytest.raises(TypeError, match="source text"):
            artifact_react.parse_project('{"src/App.tsx": 3}')


class TestManifestTitle:
    def test_the_declared_title(self) -> None:
        assert artifact_react.manifest_title(FILES) == "Sales app"

    @pytest.mark.parametrize(
        "files",
        [
            {},
            {"artifact.json": "nope"},
            {"artifact.json": '{"title": "  "}'},
            {"artifact.json": '{"title": 3}'},
            {"artifact.json": "[]"},
        ],
    )
    def test_no_usable_title_is_none(self, files: dict[str, str]) -> None:
        assert artifact_react.manifest_title(files) is None


class TestFormatErrors:
    def test_structured_lines_with_locations(self) -> None:
        text = artifact_react.format_errors(
            (
                BuildError("build", "Syntax Error", "src/App.tsx", 1, 51),
                BuildError("validation", "Import `axios` is not in the template.", "src/App.tsx"),
                BuildError("builder_disabled", "The React artifact builder is not enabled."),
                BuildError("build", "odd", "src/App.tsx", 2),
            )
        )
        assert "nothing was published" in text
        assert "- [build] src/App.tsx:1:51 Syntax Error" in text
        assert "- [validation] src/App.tsx Import `axios`" in text
        assert "- [builder_disabled] The React artifact builder" in text
        assert "- [build] src/App.tsx:2 odd" in text


class TestBuildEnvelope:
    async def test_a_built_project_stores_source_and_document(self) -> None:
        result = BuildResult(ok=True, html=BUILT, cache_key="abc", js_bytes=3, css_bytes=2)
        with patch.object(artifact_react, "build_project", AsyncMock(return_value=result)) as build:
            data = await artifact_react.build_envelope(FILES)
        build.assert_awaited_once_with(FILES)
        assert isinstance(data, bytes)
        version = artifact_react.decode(data)
        assert version.files == FILES
        assert version.built_html == BUILT
        assert version.cache_key == "abc"
        assert artifact_react.envelope_problem(data) is None

    async def test_a_failed_build_returns_errors_and_no_bytes(self) -> None:
        errors = (BuildError("builder_disabled", "not enabled"),)
        result = BuildResult(ok=False, errors=errors)
        with patch.object(artifact_react, "build_project", AsyncMock(return_value=result)):
            assert await artifact_react.build_envelope(FILES) == errors


class TestDecode:
    @pytest.mark.parametrize(
        "data",
        [
            b"\xff\xfe",
            b"not json",
            b"[]",
            b'{"format": "other"}',
            b'{"format": "react-app/1", "files": [], "built_html": "x", "build": {}}',
            b'{"format": "react-app/1", "files": {}, "built_html": "", "build": {}}',
            b'{"format": "react-app/1", "files": {"a": 1}, "built_html": "x", "build": {}}',
        ],
    )
    def test_not_an_envelope(self, data: bytes) -> None:
        with pytest.raises(ValueError, match="not a React artifact envelope"):
            artifact_react.decode(data)


class TestEnvelopeProblem:
    def test_an_unbuilt_project_is_refused(self) -> None:
        problem = artifact_react.envelope_problem(json.dumps({"files": FILES}).encode())
        assert problem is not None and "built first" in problem

    def test_an_off_allowlist_source_is_refused(self) -> None:
        files = {**FILES, "src/App.tsx": 'import axios from "axios";'}
        data = json.loads(_envelope())
        data["files"] = files
        problem = artifact_react.envelope_problem(json.dumps(data).encode())
        assert problem is not None and "axios" in problem


def _version(media_type: ArtifactMediaType) -> ArtifactVersion:
    return ArtifactVersion(
        id=uuid.uuid4(),
        artifact_id=uuid.uuid4(),
        number=1,
        media_type=media_type.value,
        size_bytes=1,
        sha256="0" * 64,
        storage_path="artifacts/x/y/z",
        bindings=[],
        actions=[],
    )


class TestServing:
    def test_a_react_version_renders_its_built_document(self) -> None:
        document = artifacts.render(
            _version(ArtifactMediaType.REACT), _envelope(), title="Sales", nonce="n", live=False
        )
        assert b'<div id="root">Hi</div>' in document
        assert b"src/App.tsx" not in document

    def test_an_html_version_renders_as_written(self) -> None:
        document = artifacts.render(
            _version(ArtifactMediaType.HTML),
            b"<!doctype html><html><body>Old page</body></html>",
            title="Old",
            nonce="n",
            live=False,
        )
        assert b"Old page" in document

    def test_a_markdown_version_still_renders(self) -> None:
        document = artifacts.render(
            _version(ArtifactMediaType.MARKDOWN), b"# Notes", title="Notes", nonce="n", live=False
        )
        assert b"<h1>Notes</h1>" in document

    def test_publish_problem_accepts_a_built_envelope(self) -> None:
        assert (
            artifacts.publish_problem(
                name="sales-app", media_type=ArtifactMediaType.REACT, data=_envelope()
            )
            is None
        )

    def test_publish_problem_refuses_an_unbuilt_project(self) -> None:
        problem = artifacts.publish_problem(
            name="sales-app",
            media_type=ArtifactMediaType.REACT,
            data=json.dumps({"files": FILES}).encode(),
        )
        assert problem is not None and "built first" in problem
