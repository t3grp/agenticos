"""The help distribution preserves its paths and original legal notices."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

mkdocs_config = pytest.importorskip("mkdocs.config.defaults")
mkdocs_files = pytest.importorskip("mkdocs.structure.files")

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("t3_help_hooks", ROOT / "scripts/t3_help_hooks.py")
assert SPEC is not None and SPEC.loader is not None
hooks = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hooks)


def test_imported_article_links_keep_their_path_and_fragment() -> None:
    config = mkdocs_config.MkDocsConfig()
    config.site_url = "https://os.t3.group/help/"
    source = '<a href="https://vstorm-co.github.io/agenticos/channels/#the-public-api">API</a>'
    assert hooks.on_post_page(source, config=config, page=SimpleNamespace(url="channels.html")) == (
        '<a href="https://os.t3.group/help/channels/#the-public-api">API</a>'
    )


def test_upstream_source_and_other_sites_remain_external() -> None:
    config = mkdocs_config.MkDocsConfig()
    config.site_url = "https://os.t3.group/help/"
    source = "https://github.com/vstorm-co/agenticos https://vstorm-co.github.io/agenticos-other/"
    assert (
        hooks.on_post_page(source, config=config, page=SimpleNamespace(url="index.html")) == source
    )


def test_mermaid_pages_load_the_local_runtime_before_material_mounts_diagrams() -> None:
    config = mkdocs_config.MkDocsConfig()
    config.site_url = "https://os.t3.group/help/"
    page = SimpleNamespace(url="about/guide.html")
    source = (
        "<!doctype html><html><head></head><body>"
        '<pre><code class="mermaid">graph TD</code></pre></body></html>'
    )
    output = hooks.on_post_page(source, config=config, page=page)
    tag = '<script src="../assets/lib/mermaid-12.1.0.min.js"></script>'
    assert tag in output
    assert output.index(tag) < output.index("</head>")
    assert "unpkg.com/mermaid" not in output


def test_non_mermaid_pages_do_not_load_the_diagram_runtime() -> None:
    config = mkdocs_config.MkDocsConfig()
    config.site_url = "https://os.t3.group/help/"
    source = "<!doctype html><html><head></head><body>No diagrams</body></html>"
    output = hooks.on_post_page(source, config=config, page=SimpleNamespace(url="index.html"))
    assert output == source


def test_distribution_contains_the_original_license_and_notice(tmp_path: Path) -> None:
    config = mkdocs_config.MkDocsConfig()
    config.site_dir = str(tmp_path)
    files = hooks.on_files(mkdocs_files.Files([]), config=config)
    assert {file.src_uri for file in files} == {"LICENSE", "NOTICE"}
    for file in files:
        file.copy_file()
        assert Path(file.abs_dest_path).read_bytes() == (ROOT / file.src_uri).read_bytes()


def test_aliases_cover_flat_pages_and_directory_indexes_without_publishing_new_pages(
    tmp_path: Path,
) -> None:
    for name in ("index.html", "404.html", "channels.html", "about/index.html", "raw.html"):
        page = tmp_path / name
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text("<html></html>")
    (tmp_path / "raw").write_text("Existing extensionless asset")
    aliases = hooks.build_aliases(tmp_path)
    assert aliases[""] == "index.html"
    assert aliases["channels"] == "channels.html"
    assert aliases["channels/index.html"] == "channels.html"
    assert aliases["channels/index"] == "channels.html"
    assert aliases["about"] == "about/index.html"
    assert aliases["about/index"] == "about/index.html"
    assert "raw" not in aliases
    assert "404" not in aliases
    assert "unpublished" not in aliases
    assert not any((tmp_path / alias).is_file() for alias in aliases if alias)


def test_built_alias_manifest_matches_the_finished_files(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<html></html>")
    config = mkdocs_config.MkDocsConfig()
    config.site_dir = str(tmp_path)
    hooks.on_post_build(config=config)
    manifest = json.loads((tmp_path / "t3-help-aliases.json").read_text())
    assert manifest == {"": "index.html", "index": "index.html"}
    assert (tmp_path / hooks.MERMAID_SCRIPT).read_bytes() == hooks.MERMAID_SOURCE.read_bytes()


def test_missing_home_page_and_colliding_aliases_fail_the_build(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="home page"):
        hooks.build_aliases(tmp_path)
    (tmp_path / "index.html").write_text("<html></html>")
    (tmp_path / "guide.html").write_text("<html></html>")
    (tmp_path / "guide").mkdir()
    (tmp_path / "guide/index.html").write_text("<html></html>")
    with pytest.raises(ValueError, match="Conflicting"):
        hooks.build_aliases(tmp_path)
