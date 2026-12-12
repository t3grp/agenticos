"""Keep the fork's published help and redistribution notices on its own host."""

import json
import posixpath
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from mkdocs.structure.files import File

if TYPE_CHECKING:
    from mkdocs.config.defaults import MkDocsConfig
    from mkdocs.structure.files import Files
    from mkdocs.structure.pages import Page

ROOT = Path(__file__).resolve().parent.parent
UPSTREAM_DOCS = "https://vstorm-co.github.io/agenticos"
MERMAID_SCRIPT = "assets/lib/mermaid-12.1.0.min.js"
MERMAID_SOURCE = ROOT / "backend/app/core/catalog/artifact_lib/mermaid-12.1.0.min.js"
MERMAID_CLASS = re.compile(r'\bclass=["\'][^"\']*\bmermaid\b[^"\']*["\']')


def on_files(files: Files, *, config: MkDocsConfig) -> Files:
    """Publish the original licence and copyright notice beside the articles."""
    for name in ("LICENSE", "NOTICE"):
        files.append(File(name, str(ROOT), config.site_dir, config.use_directory_urls))
    return files


def on_post_page(output: str, *, config: MkDocsConfig, page: Page, **_kwargs: object) -> str:
    """Retain imported links and load Mermaid locally only on diagram pages."""
    output = output.replace(f"{UPSTREAM_DOCS}/", config.site_url)
    if MERMAID_CLASS.search(output):
        if "</head>" not in output:
            raise ValueError("Help page with Mermaid diagrams has no closing head tag")
        page_directory = posixpath.dirname(page.url) or "."
        script_url = posixpath.relpath(MERMAID_SCRIPT, page_directory)
        script = f'<script src="{script_url}"></script>\n'
        output = output.replace("</head>", f"{script}</head>", 1)
    return output.replace(
        f"{config.site_url}assets/social-preview.png", f"{config.site_url}assets/t3-help.svg"
    )


def build_aliases(site: Path) -> dict[str, str]:
    """Map legacy article URLs to real canonical files, never to unpublished pages."""
    aliases: dict[str, str] = {}
    for page in sorted(site.rglob("*.html")):
        name = page.relative_to(site).as_posix()
        if name == "404.html":
            continue
        if not re.fullmatch(r"[A-Za-z0-9_./-]+", name):
            raise ValueError(f"Unsupported published help path: {name}")
        stem = name.removesuffix(".html")
        sources = {stem}
        if page.name == "index.html":
            sources.add(name.removesuffix("index.html").rstrip("/"))
        else:
            sources.update({f"{stem}/index", f"{stem}/index.html"})
        for source in sorted(sources):
            if source and (site / source).is_file():
                continue
            if source in aliases and aliases[source] != name:
                raise ValueError(f"Conflicting help alias: {source}")
            aliases[source] = name
    if aliases.get("") != "index.html":
        raise ValueError("Help build has no home page")
    return dict(sorted(aliases.items()))


def on_post_build(*, config: MkDocsConfig) -> None:
    """Copy shared runtime assets and give the frontend exact help redirects."""
    site = Path(config.site_dir)
    mermaid = site / MERMAID_SCRIPT
    mermaid.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(MERMAID_SOURCE, mermaid)
    (site / "t3-help-aliases.json").write_text(
        json.dumps(build_aliases(site), indent=2) + "\n", encoding="utf-8"
    )
