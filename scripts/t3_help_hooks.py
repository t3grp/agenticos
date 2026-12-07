"""Keep the fork's published help and redistribution notices on its own host."""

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
