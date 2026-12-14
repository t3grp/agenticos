"""A React artifact version's stored form (issue #411, slice 3).

A version of media type ``application/vnd.agenticos.react-app+json`` stores
one JSON envelope: the source project the agent submitted, and the HTML the
builder derived from it at publish time. Serving reads the built document
out of the envelope, so the content route, CSP, grants, public links and
export see exactly the document an HTML version would carry, and no build
runs on a read. The source stays in the envelope so ``read_artifact`` can
hand the project back for revision, and a rebuild is a republish.

The envelope is written only by :func:`build_envelope`, after a successful
build; a failed build produces errors for the model and no bytes to store,
so nothing publishes on failure.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass

from app.services.artifact_builder import BUILDER_VERSION, BuildError, build_project
from app.services.artifact_project import TEMPLATE, validate_project

ENVELOPE_FORMAT = "react-app/1"


@dataclass(frozen=True)
class ReactVersion:
    """A decoded envelope: source files and the document built from them."""

    files: dict[str, str]
    built_html: str
    cache_key: str


def parse_project(text: str) -> dict[str, str]:
    """The file map in a project submission, or an error saying how.

    ``ValueError`` for a submission that is not a project, ``TypeError``
    where a file does not map a path to its source text.

    Accepts ``{"files": {path: source}}`` - the shape ``read_artifact``
    returns for a React version, so an edit round-trips - or the bare file
    map itself.
    """
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as invalid:
        raise ValueError(
            "A React project is JSON: "
            '{"files": {"src/App.tsx": "...", "artifact.json": "..."}}. '
            f"This is not valid JSON ({invalid.msg} at line {invalid.lineno})."
        ) from invalid
    files = payload.get("files") if isinstance(payload, dict) else None
    if files is None and isinstance(payload, dict):
        files = payload
    if not isinstance(files, dict) or not files:
        raise ValueError(
            'A React project is {"files": {path: source}} with at least '
            "`src/App.tsx` and `artifact.json`."
        )
    for path, source in files.items():
        if not isinstance(path, str) or not isinstance(source, str):
            raise TypeError(
                f"Project file {path!r} must map a path to its source text."
            )
    return dict(files)


def project_text(files: Mapping[str, str]) -> str:
    """The canonical project submission ``read_artifact`` hands back."""
    return json.dumps({"files": dict(sorted(files.items()))}, indent=2) + "\n"


def manifest_title(files: Mapping[str, str]) -> str | None:
    """The title `artifact.json` declares, when it declares a usable one."""
    try:
        manifest = json.loads(files.get("artifact.json", ""))
    except json.JSONDecodeError:
        return None
    title = manifest.get("title") if isinstance(manifest, dict) else None
    return title.strip()[:200] if isinstance(title, str) and title.strip() else None


def format_errors(errors: tuple[BuildError, ...]) -> str:
    """Build errors as the model reads them: one structured line each."""
    lines = ["The React project did not build; nothing was published. Fix and publish again:"]
    for error in errors:
        where = ""
        if error.path:
            where = f" {error.path}"
            if error.line is not None:
                where += f":{error.line}"
                if error.column is not None:
                    where += f":{error.column}"
        lines.append(f"- [{error.code}]{where} {error.message}")
    return "\n".join(lines)


async def build_envelope(files: Mapping[str, str]) -> bytes | tuple[BuildError, ...]:
    """Build `files` and return the version bytes, or the build's errors.

    The builder is invoked only when `ARTIFACT_REACT_BUILDER_ENABLED` is on
    (it refuses with ``builder_disabled`` otherwise), validates the import
    allowlist before any subprocess, and caches by source hash - an
    identical republish is a cache hit with identical envelope bytes, so
    the publish path's unchanged check still holds.
    """
    result = await build_project(files)
    if not result.ok or result.html is None:
        return result.errors
    envelope = {
        "format": ENVELOPE_FORMAT,
        "template": TEMPLATE,
        "files": dict(sorted(files.items())),
        "built_html": result.html,
        "build": {
            "cache_key": result.cache_key,
            "builder_version": BUILDER_VERSION,
            "js_bytes": result.js_bytes,
            "css_bytes": result.css_bytes,
        },
    }
    return json.dumps(envelope, sort_keys=True).encode("utf-8")


def decode(data: bytes) -> ReactVersion:
    """The envelope in `data`, or ``ValueError`` when it is not one.

    A version row of the React media type only ever holds bytes
    :func:`build_envelope` wrote, so a failure here means storage and the
    row disagree; callers serving the page let it surface as not-found
    rather than serving source as a document.
    """
    try:
        envelope = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as invalid:
        raise ValueError("not a React artifact envelope") from invalid
    if not isinstance(envelope, dict) or envelope.get("format") != ENVELOPE_FORMAT:
        raise ValueError("not a React artifact envelope")
    files = envelope.get("files")
    built = envelope.get("built_html")
    build = envelope.get("build")
    if (
        not isinstance(files, dict)
        or not all(isinstance(p, str) and isinstance(s, str) for p, s in files.items())
        or not isinstance(built, str)
        or not built
        or not isinstance(build, dict)
    ):
        raise ValueError("not a React artifact envelope")
    return ReactVersion(
        files=dict(files),
        built_html=built,
        cache_key=str(build.get("cache_key", "")),
    )


def envelope_problem(data: bytes) -> str | None:
    """Why these bytes cannot stand as a React version, or ``None``.

    Checked at publish so no caller can store an unbuilt project, or one
    whose source breaks the import allowlist, under the React media type:
    the built document in the envelope is the only thing ever served, and
    it must have come from a build of this source.
    """
    try:
        version = decode(data)
    except ValueError:
        return (
            "A React version stores a built project envelope; publish the "
            "project through `publish_artifact` so it is built first."
        )
    problems = validate_project(version.files)
    if problems:
        return problems[0].message
    return None
