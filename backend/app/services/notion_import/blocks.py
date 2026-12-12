"""Notion blocks -> Markdown for a record's page body.

Attachments and images are *listed*, not fetched, in slice 1: a Notion file
URL expires, so storing it would store a dead link, and fetching bytes needs
the media caps and byte-count verification the follow-up slice owns. The
body carries a visible placeholder naming the file, and the record plan
carries the attachment list. Unsupported blocks likewise become a visible
placeholder plus a warning - nothing is silently dropped.

Internal page links rewrite through the id map when the target is known
(``notion:<page-id>`` -> the target record reference the caller supplies);
unknown targets keep their source URL and are reported as broken links.
"""

from dataclasses import dataclass, field
from typing import Any

MAX_BODY_MARKDOWN = 100_000  # matches the record body ceiling in the schemas


@dataclass
class BlockResult:
    markdown: str
    attachments: list[dict[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    broken_links: list[str] = field(default_factory=list)


def rich_text(parts: Any, id_map: dict[str, str], broken: list[str]) -> str:
    if not isinstance(parts, list):
        return ""
    out: list[str] = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        text = str(part.get("plain_text", ""))
        mention = part.get("mention") or {}
        page_id = ""
        if isinstance(mention, dict):
            page_id = str((mention.get("page") or {}).get("id", ""))
        href = part.get("href")
        annotations = part.get("annotations") or {}
        if page_id:
            target = id_map.get(page_id) or id_map.get(f"notion:{page_id}")
            if target:
                out.append(f"[{text or target}]({target})")
            else:
                broken.append(page_id)
                out.append(f"[{text}]({href})" if href else text)
            continue
        if annotations.get("code"):
            text = f"`{text}`"
        if annotations.get("bold"):
            text = f"**{text}**"
        if annotations.get("italic"):
            text = f"*{text}*"
        if annotations.get("strikethrough"):
            text = f"~~{text}~~"
        if href:
            text = f"[{text}]({href})"
        out.append(text)
    return "".join(out)


def _file_name(payload: dict[str, Any], fallback: str) -> str:
    caption = payload.get("caption") or []
    name = "".join(p.get("plain_text", "") for p in caption if isinstance(p, dict)).strip()
    return name or fallback


def blocks_to_markdown(
    blocks: list[dict[str, Any]], id_map: dict[str, str] | None = None
) -> BlockResult:
    result = BlockResult(markdown="")
    lines: list[str] = []
    _render(blocks, id_map or {}, result, lines, depth=0)
    markdown = "\n\n".join(line for line in lines if line.strip())
    if len(markdown) > MAX_BODY_MARKDOWN:
        result.warnings.append(
            f"body truncated to {MAX_BODY_MARKDOWN} characters (was {len(markdown)})"
        )
        markdown = markdown[:MAX_BODY_MARKDOWN]
    result.markdown = markdown
    return result


def _render(
    blocks: list[dict[str, Any]],
    id_map: dict[str, str],
    result: BlockResult,
    lines: list[str],
    depth: int,
) -> None:
    for block in blocks:
        if not isinstance(block, dict):
            continue
        block_type = str(block.get("type", ""))
        payload = block.get(block_type) or {}
        if not isinstance(payload, dict):
            payload = {}
        text = rich_text(payload.get("rich_text"), id_map, result.broken_links)
        indent = "  " * depth
        if block_type == "paragraph":
            if text:
                lines.append(indent + text)
        elif block_type in ("heading_1", "heading_2", "heading_3"):
            level = int(block_type[-1])
            lines.append(f"{'#' * level} {text}")
        elif block_type == "bulleted_list_item":
            lines.append(f"{indent}- {text}")
        elif block_type == "numbered_list_item":
            lines.append(f"{indent}1. {text}")
        elif block_type == "to_do":
            mark = "x" if payload.get("checked") else " "
            lines.append(f"{indent}- [{mark}] {text}")
        elif block_type == "quote":
            lines.append(f"> {text}")
        elif block_type == "callout":
            lines.append(f"> {text}")
        elif block_type == "code":
            language = str(payload.get("language", ""))
            lines.append(f"```{language}\n{text}\n```")
        elif block_type == "divider":
            lines.append("---")
        elif block_type == "toggle":
            lines.append(f"{indent}- {text}")
        elif block_type in ("image", "file", "pdf", "video", "audio"):
            name = _file_name(payload, f"{block_type} attachment")
            kind = str(payload.get("type", "file"))
            external_url = ""
            if kind == "external":
                external_url = str((payload.get("external") or {}).get("url", ""))
            result.attachments.append(
                {"name": name, "kind": block_type, "source": kind, "external_url": external_url}
            )
            lines.append(f"[{block_type}: {name} - listed, not fetched in slice 1]")
        elif block_type == "child_page":
            title = str(payload.get("title", "Untitled page"))
            target = id_map.get(str(block.get("id", "")))
            lines.append(f"[{title}]({target})" if target else f"[{title}]")
            if not target:
                result.broken_links.append(str(block.get("id", "")))
        elif block_type == "table_row":
            cells = [
                rich_text(cell, id_map, result.broken_links)
                for cell in payload.get("cells", [])
                if isinstance(cell, list)
            ]
            lines.append("| " + " | ".join(cells) + " |")
        elif block_type in ("table", "column_list", "column", "synced_block"):
            if block_type == "synced_block":
                result.warnings.append("synced_block rendered from its children snapshot")
        else:
            result.warnings.append(f"unsupported block type {block_type!r} kept as a placeholder")
            lines.append(f"> [Unsupported block: {block_type}]" + (f" {text}" if text else ""))
        children = block.get("children")
        if isinstance(children, list) and children:
            _render(children, id_map, result, lines, depth + 1)
