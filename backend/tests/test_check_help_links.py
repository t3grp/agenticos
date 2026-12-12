"""The help auditor follows browser URL resolution and refuses incomplete output."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "check_help_links", Path(__file__).resolve().parents[2] / "scripts/check_help_links.py"
)
assert SPEC is not None and SPEC.loader is not None
checker = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = checker
SPEC.loader.exec_module(checker)


def write(site: Path, name: str, text: str) -> None:
    page = site / name
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(text)


def test_audit_covers_every_page_and_each_href_src_and_svg_fragment(tmp_path: Path) -> None:
    write(
        tmp_path,
        "index.html",
        '<a href="guide/?v=1#heading">Guide</a><img src="image%20one.svg#mark">',
    )
    write(tmp_path, "guide/index.html", '<h1 id="heading">Guide</h1><a href="../">Home</a>')
    write(tmp_path, "image one.svg", '<svg xmlns="http://www.w3.org/2000/svg"><g id="mark"/></svg>')
    result = checker.audit(tmp_path, "https://os.t3.group/help/")
    assert result["html_documents"] == 2
    assert result["references"] == 3
    assert result["counts"] == {"valid_file": 1, "valid_fragment": 2}
    assert result["broken_references"] == 0
    assert len(result["records"]) == result["references"]


def test_base_href_named_anchors_encoded_fragments_and_text_directives(tmp_path: Path) -> None:
    write(tmp_path, "index.html", '<a name="a b"></a><a href="#:~:text=hello">Text</a>')
    write(tmp_path, "nested/index.html", '<base href="../"><a href="index.html#a%20b">Named</a>')
    result = checker.audit(tmp_path, "https://os.t3.group/help/")
    assert result["references"] == 3
    assert result["broken_references"] == 0
    assert result["counts"]["valid_fragment"] == 1


def test_external_provenance_app_home_and_embedded_resources_remain_classified(
    tmp_path: Path,
) -> None:
    write(
        tmp_path,
        "index.html",
        '<a href="https://github.com/t3grp/agenticos/blob/t3/docs/design/a.md">Source</a>'
        '<a href="https://os.t3.group">App</a><a href="mailto:example@example.com">Mail</a>'
        '<img src="data:image/png;base64,abc">',
    )
    result = checker.audit(tmp_path, "https://os.t3.group/help/")
    assert result["counts"] == {"app_home": 1, "embedded": 1, "external": 1, "non_web_scheme": 1}
    assert result["references"] == 4
    assert result["broken_references"] == 0


@pytest.mark.parametrize(
    ("html", "status"),
    [
        ('<a href="absent/">Missing page</a>', "missing_file"),
        ('<a href="#absent">Missing fragment</a>', "missing_fragment"),
        ('<img src="image.svg#absent">', "missing_fragment"),
        ('<img src="">', "empty_resource"),
        ('<a href="https://[broken">Invalid URL</a>', "invalid_url"),
        ('<a href="../unpublished/">Escapes help</a>', "outside_help"),
        ('<a href="/help-other/">Wrong prefix</a>', "outside_help"),
        ('<a href="https://os.t3.group/help/../">Escaped root</a>', "outside_help"),
        ('<img src="{{unexpanded}}">', "missing_file"),
    ],
)
def test_broken_targets_are_recorded_instead_of_silently_excluded(
    tmp_path: Path, html: str, status: str
) -> None:
    write(tmp_path, "index.html", html)
    write(tmp_path, "image.svg", '<svg xmlns="http://www.w3.org/2000/svg"><g id="known"/></svg>')
    result = checker.audit(tmp_path, "https://os.t3.group/help/")
    assert result["broken_references"] == 1
    assert result["records"][0]["status"] == status


def test_empty_or_broken_sites_fail_the_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = tmp_path / "audit.json"
    monkeypatch.setattr(
        sys, "argv", ["check_help_links.py", str(tmp_path), "--report", str(report)]
    )
    assert checker.main() == 1
    write(tmp_path, "index.html", '<a href="missing.html">Missing</a>')
    assert checker.main() == 1
    write(tmp_path, "missing.html", '<h1 id="ok">Target</h1>')
    assert checker.main() == 0


def test_duplicate_attributes_do_not_hide_a_broken_reference(tmp_path: Path) -> None:
    write(tmp_path, "index.html", '<a href="missing.html" href="#known" id="known">Link</a>')
    result = checker.audit(tmp_path, "https://os.t3.group/help/")
    assert result["references"] == 2
    assert result["broken_references"] == 1
    assert result["counts"] == {"missing_file": 1, "valid_fragment": 1}


def test_flat_aliases_resolve_legacy_paths_queries_and_fragments(tmp_path: Path) -> None:
    write(
        tmp_path,
        "index.html",
        '<a href="guide/?q=1#heading">Guide</a>'
        '<a href="guide/index.html#heading">Old file</a>'
        '<a href="guide.html#heading">Canonical</a>',
    )
    write(tmp_path, "guide.html", '<h1 id="heading">Guide</h1>')
    write(
        tmp_path,
        "t3-help-aliases.json",
        json.dumps({"": "index.html", "guide": "guide.html", "guide/index.html": "guide.html"}),
    )
    result = checker.audit(tmp_path, "https://os.t3.group/help/", flat_aliases=True)
    assert result["broken_references"] == 0
    assert result["aliases"] == 3
    assert result["counts"] == {"valid_fragment": 3}
    assert {record["target_file"] for record in result["records"]} == {"guide.html"}


def test_flat_alias_mode_never_guesses_an_unpublished_target(tmp_path: Path) -> None:
    write(tmp_path, "index.html", '<a href="unpublished/">Missing</a>')
    write(tmp_path, "t3-help-aliases.json", json.dumps({"": "index.html"}))
    result = checker.audit(tmp_path, "https://os.t3.group/help/", flat_aliases=True)
    assert result["broken_references"] == 1
    assert result["records"][0]["status"] == "missing_file"


@pytest.mark.parametrize(
    "aliases",
    [
        [],
        {},
        {"": "missing.html"},
        {"": "index.html", "guide": "../private.html"},
        {"": "index.html", "guide": "missing.html"},
        {"": "index.html", "index.html": "index.html"},
        {"": "index.html", "LICENSE": "index.html"},
    ],
)
def test_alias_manifest_refuses_incomplete_or_unsafe_paths(tmp_path: Path, aliases: object) -> None:
    write(tmp_path, "index.html", "<html></html>")
    write(tmp_path, "LICENSE", "Original license")
    write(tmp_path, "t3-help-aliases.json", json.dumps(aliases))
    with pytest.raises(ValueError):
        checker.audit(tmp_path, "https://os.t3.group/help/", flat_aliases=True)
