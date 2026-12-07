"""The help distribution preserves its paths and original legal notices."""

import importlib.util
from pathlib import Path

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
    assert hooks.on_post_page(source, config=config, page=object()) == (
        '<a href="https://os.t3.group/help/channels/#the-public-api">API</a>'
    )


def test_upstream_source_and_other_sites_remain_external() -> None:
    config = mkdocs_config.MkDocsConfig()
    config.site_url = "https://os.t3.group/help/"
    source = "https://github.com/vstorm-co/agenticos https://vstorm-co.github.io/agenticos-other/"
    assert hooks.on_post_page(source, config=config) == source


def test_distribution_contains_the_original_license_and_notice(tmp_path: Path) -> None:
    config = mkdocs_config.MkDocsConfig()
    config.site_dir = str(tmp_path)
    files = hooks.on_files(mkdocs_files.Files([]), config=config)
    assert {file.src_uri for file in files} == {"LICENSE", "NOTICE"}
    for file in files:
        file.copy_file()
        assert Path(file.abs_dest_path).read_bytes() == (ROOT / file.src_uri).read_bytes()
