"""Audit every static href/src and HTML/SVG fragment in a built help site."""

import argparse
import json
import posixpath
from collections import Counter
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import NotRequired, TypedDict
from urllib.parse import unquote, urljoin, urlsplit


@dataclass(frozen=True)
class Link:
    page: str
    line: int
    tag: str
    attribute: str
    target: str


class Reference(TypedDict):
    page: str
    line: int
    tag: str
    attribute: str
    target: str
    resolved: str
    status: str
    target_file: NotRequired[str]
    fragment: NotRequired[str]


class Report(TypedDict):
    site_url: str
    aliases: int
    html_documents: int
    references: int
    counts: dict[str, int]
    broken_references: int
    records: list[Reference]


class Document(HTMLParser):
    def __init__(self, page: str, text: str) -> None:
        super().__init__(convert_charrefs=True)
        self.page = page
        self.links: list[Link] = []
        self.anchors: set[str] = set()
        self.base: str | None = None
        self.feed(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values: dict[str, str | None] = {}
        for name, value in attrs:
            values.setdefault(name, value)
        if values.get("id"):
            self.anchors.add(str(values["id"]))
        if tag == "a" and values.get("name"):
            self.anchors.add(str(values["name"]))
        if tag == "base" and "href" in values and self.base is None:
            self.base = values["href"] or ""
        for name, value in attrs:
            if name in {"href", "src", "xlink:href"}:
                self.links.append(Link(self.page, self.getpos()[0], tag, name, value or ""))

    handle_startendtag = handle_starttag


def read_aliases(site: Path) -> dict[str, str]:
    """Validate the same finite redirect map consumed by the frontend build."""
    raw = json.loads((site / "t3-help-aliases.json").read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("") != "index.html":
        raise ValueError("Invalid help alias manifest")
    aliases: dict[str, str] = {}
    for source, target in raw.items():
        if not isinstance(source, str) or not isinstance(target, str):
            raise ValueError("Help aliases must map strings to strings")
        for value in (source, target):
            if value and (
                not all(c.isascii() and (c.isalnum() or c in "_./-") for c in value)
                or any(part in {"", ".", ".."} for part in value.split("/"))
            ):
                raise ValueError(f"Unsafe help alias path: {value}")
        if source == target or not target.endswith(".html") or not (site / target).is_file():
            raise ValueError(f"Invalid help alias target: {target}")
        if source and (site / source).is_file():
            raise ValueError(f"Help alias shadows a published file: {source}")
        aliases[source] = target
    return aliases


def audit(site: Path, site_url: str, *, flat_aliases: bool = False) -> Report:
    site = site.resolve()
    aliases = read_aliases(site) if flat_aliases else {}
    site_url = site_url.rstrip("/") + "/"
    origin = urlsplit(site_url)
    prefix = unquote(origin.path).rstrip("/")
    html_files = sorted(
        p for p in site.rglob("*") if p.is_file() and p.suffix.lower() in {".html", ".htm"}
    )
    documents = {
        p.relative_to(site).as_posix(): Document(
            p.relative_to(site).as_posix(), p.read_text(encoding="utf-8")
        )
        for p in html_files
    }
    anchors = {name: doc.anchors for name, doc in documents.items()}
    records: list[Reference] = []
    for name, doc in documents.items():
        current = urljoin(
            site_url, name.removesuffix("index.html") if Path(name).name == "index.html" else name
        )
        for link in doc.links:
            record: Reference = {
                "page": link.page,
                "line": link.line,
                "tag": link.tag,
                "attribute": link.attribute,
                "target": link.target,
                "resolved": "",
                "status": "",
            }
            raw = link.target.strip()
            try:
                base = urljoin(current, doc.base) if doc.base else current
                resolved = urljoin(current if link.tag == "base" else base, raw)
                parts = urlsplit(resolved)
            except ValueError:
                record["status"] = "invalid_url"
                records.append(record)
                continue
            record["resolved"] = resolved
            if raw.startswith("data:"):
                record.update(
                    target="data:<embedded>", resolved="data:<embedded>", status="embedded"
                )
            elif parts.scheme not in {"http", "https"}:
                record["status"] = "non_web_scheme"
            elif parts.netloc.lower() != origin.netloc.lower():
                record["status"] = "external"
            else:
                path = posixpath.normpath(unquote(parts.path or "/"))
                if path != prefix and not path.startswith(prefix + "/"):
                    # Only explicit links to the application homepage leave help intentionally.
                    raw_parts = urlsplit(raw)
                    explicit_app_home = (
                        path == "/"
                        and raw_parts.scheme in {"http", "https"}
                        and raw_parts.path in {"", "/"}
                    )
                    record["status"] = "app_home" if explicit_app_home else "outside_help"
                else:
                    relative = path.removeprefix(prefix).lstrip("/")
                    target = site / aliases.get(relative, relative)
                    if target.is_dir():
                        target /= "index.html"
                    record["target_file"] = target.relative_to(site).as_posix()
                    fragment = unquote(parts.fragment).split(":~:", 1)[0]
                    record["fragment"] = fragment
                    if not raw and link.attribute != "href":
                        record["status"] = "empty_resource"
                    elif not target.is_file():
                        record["status"] = "missing_file"
                    elif fragment and target.suffix.lower() in {".html", ".htm", ".svg"}:
                        key = target.relative_to(site).as_posix()
                        if key not in anchors:
                            anchors[key] = Document(key, target.read_text(encoding="utf-8")).anchors
                        record["status"] = (
                            "valid_fragment" if fragment in anchors[key] else "missing_fragment"
                        )
                    else:
                        record["status"] = "valid_file"
            records.append(record)
    broken = [
        r
        for r in records
        if r["status"]
        in {"empty_resource", "missing_file", "missing_fragment", "invalid_url", "outside_help"}
    ]
    return {
        "site_url": site_url,
        "aliases": len(aliases),
        "html_documents": len(documents),
        "references": len(records),
        "counts": dict(sorted(Counter(str(r["status"]) for r in records).items())),
        "broken_references": len(broken),
        "records": records,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", type=Path)
    parser.add_argument("--site-url", default="https://os.t3.group/help/")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--flat-aliases", action="store_true")
    args = parser.parse_args()
    report = audit(args.site, args.site_url, flat_aliases=args.flat_aliases)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "records"}, indent=2))
    return int(not report["html_documents"] or bool(report["broken_references"]))


if __name__ == "__main__":
    raise SystemExit(main())
