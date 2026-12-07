"""Keep the fork's published help and redistribution notices on its own host."""

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from mkdocs.structure.files import File

if TYPE_CHECKING:
    from mkdocs.config.defaults import MkDocsConfig
    from mkdocs.structure.files import Files

ROOT = Path(__file__).resolve().parent.parent
UPSTREAM_DOCS = "https://vstorm-co.github.io/agenticos"


def on_files(files: Files, *, config: MkDocsConfig) -> Files:
    """Publish the original licence and copyright notice beside the articles."""
    for name in ("LICENSE", "NOTICE"):
        files.append(File(name, str(ROOT), config.site_dir, config.use_directory_urls))
    return files


def on_post_page(output: str, *, config: MkDocsConfig, **_kwargs: object) -> str:
    """Retain article paths and fragments in absolute links from imported text."""
    output = output.replace(f"{UPSTREAM_DOCS}/", config.site_url)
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
    """Give the frontend exact redirects derived from the finished public corpus."""
    site = Path(config.site_dir)
    (site / "t3-help-aliases.json").write_text(
        json.dumps(build_aliases(site), indent=2) + "\n", encoding="utf-8"
    )
