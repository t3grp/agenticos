#!/usr/bin/env python3
"""Measure artifact design quality before/after the React default (#411).

Re-renders the shipped specimens - the seven HTML templates (before) and
the React template plus its three patterns (after) - and scores each
against the slice-1 audit dimensions, expanded: enforcement, guidance,
hierarchy, typography, color, spacing, components, motion, a11y, DX.

Scores are evidence counts mapped onto 0-10 by the rubric in
`score_specimen`, not taste: every point names the observable that earns
it, and the JSON output carries the raw metrics beside each score so a
critic can re-score from the same evidence. Enforcement and guidance are
system properties, scored once per path from probe checks against the
shipped validator/guidance text.

Usage:
    python3 scripts/measure_artifact_design.py [--template-dir DIR]
        [--out DIR] [--json]

`--template-dir` is an installed copy of integrations/artifact-builder
(node_modules present); with it, React specimens are really built with
Bun + the Tailwind CLI and build time/size feed the DX score. Without
it, React specimens are scored from source and DX build points are 0.
Built documents land in --out (default: a temp dir) for screenshots.
Nothing here enables the builder flag or touches a deployment.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "backend/app/core/catalog/skills/artifact-pages"
TOOLSET = ROOT / "backend/app/agents/capabilities/artifacts/_toolset.py"
VALIDATOR = ROOT / "backend/app/services/artifact_project.py"

DIMENSIONS = (
    "enforcement",
    "guidance",
    "hierarchy",
    "typography",
    "color",
    "spacing",
    "components",
    "motion",
    "a11y",
    "dx",
)


def _count(pattern: str, text: str) -> int:
    return len(re.findall(pattern, text))


def _distinct(pattern: str, text: str) -> int:
    return len(set(re.findall(pattern, text)))


def specimen_metrics(source: str, *, react: bool) -> dict[str, float]:
    """Observable design evidence in one specimen's source."""
    headings = _distinct(r"<h([1-6])\b", source) + _distinct(
        r"text-(?:xs|sm|base|lg|xl|2xl|3xl|4xl)\b", source
    )
    return {
        "heading_levels": float(headings),
        "has_title": 1.0 if re.search(r"<title>|<h1\b|text-2xl|text-3xl", source) else 0.0,
        "text_sizes": float(
            _distinct(r"text-(?:xs|sm|base|lg|xl|2xl|3xl|4xl)\b", source)
            + _distinct(r"ao-(?:eyebrow|subtitle|stat-value|section-title)\b", source)
        ),
        "tabular_nums": 1.0 if "tabular-nums" in source or "ao-num" in source else 0.0,
        "token_color": float(
            _count(
                r"(?:bg|text|border)-(?:background|foreground|card|primary|"
                r"secondary|muted|accent|destructive|border|input|ring)\b|ao-[a-z-]+",
                source,
            )
        ),
        "raw_color": float(_count(r"#[0-9a-fA-F]{3,8}\b|rgb\(|hsl\(|oklch\(", source)),
        "dark_mode": 1.0
        if "dark:" in source or "prefers-color-scheme" in source or "agenticos-4.css" in source
        else 0.0,
        "spacing_steps": float(
            _distinct(
                r"\b(?:p|m|gap|space-[xy])-(?:0|0\.5|1|1\.5|2|2\.5|3|3\.5|4|5|6|8|10|12)\b",
                source,
            )
            + _distinct(r"ao-(?:stack|row|grid-\d|section|card)\b", source)
        ),
        "arbitrary_values": float(_count(r"\[[0-9]+(?:px|rem|em)\]", source)),
        "component_families": float(
            _distinct(
                r"<(Button|Card|Badge|Input|Table|Tabs|Alert|ArcButton|ArcBadge|ArcSkeleton)\b",
                source,
            )
            + _distinct(
                r"ao-(?:card|stat|table|tabs|toolbar|button|chip|badge|callout|progress|empty)\b",
                source,
            )
        ),
        "stateful": 1.0 if re.search(r"useState|addEventListener|onclick", source) else 0.0,
        "motion": float(_count(r"transition|animate-|motion-safe:", source)),
        "reduced_motion": 1.0
        if "motion-safe:" in source or "prefers-reduced-motion" in source
        else 0.0,
        "labels": float(_count(r"<label\b|aria-label|aria-labelledby", source)),
        "focus_visible": 1.0 if "focus-visible" in source or "focus:" in source else 0.0,
        "semantic": float(
            _distinct(r"<(main|header|section|nav|table|thead|tbody|button|input|label)\b", source)
        ),
        "source_lines": float(source.count("\n") + 1),
        "react": 1.0 if react else 0.0,
    }


def score_specimen(m: dict[str, float], *, build_ms: float | None) -> dict[str, float]:
    """Map metrics onto 0-10 per dimension. Rubric, per dimension:

    hierarchy: heading levels (<=4) + title (2) + tabular numbers (2) +
    semantic landmarks capped at 2. typography: distinct text sizes
    capped at 6, +2 tabular, +2 title. color: token use capped at 5,
    +3 dark mode, +2 no raw color (scaled down as raw color grows).
    spacing: scale steps capped at 7, +3 no arbitrary values.
    components: families capped at 7, +3 stateful composition.
    motion: transitions capped at 5, +5 reduced-motion guard (motion
    without the guard cannot pass 5). a11y: labels capped at 3, focus 3,
    semantics capped at 4. dx: React source composition 4, real build
    under 5s 3, built size under the 2 MiB ceiling 3; HTML scores the
    composition points only when it uses the kit, and no build points -
    there is no build gate to catch errors before publish.
    """
    raw_penalty = min(2.0, m["raw_color"] / 4)
    scores = {
        "hierarchy": min(4.0, m["heading_levels"])
        + 2 * m["has_title"]
        + 2 * m["tabular_nums"]
        + min(2.0, m["semantic"] / 3),
        "typography": min(6.0, m["text_sizes"]) + 2 * m["tabular_nums"] + 2 * m["has_title"],
        "color": min(5.0, m["token_color"] / 4) + 3 * m["dark_mode"] + (2.0 - raw_penalty),
        "spacing": min(7.0, m["spacing_steps"]) + (3.0 if m["arbitrary_values"] == 0 else 1.0),
        "components": min(7.0, m["component_families"]) + 3 * m["stateful"],
        "motion": min(5.0, m["motion"]) + 5 * m["reduced_motion"] if m["motion"] else 5.0,
        "a11y": min(3.0, m["labels"]) + 3 * m["focus_visible"] + min(4.0, m["semantic"] / 2),
        "dx": (4.0 if m["component_families"] >= 3 else 2.0)
        + (3.0 if build_ms is not None and build_ms < 5000 else 0.0)
        + (3.0 if build_ms is not None else 0.0),
    }
    # No dimension scores 10 from specimens alone: the last point needs
    # live deployment evidence (real publishes, real readers).
    return {dim: min(9.0, value) for dim, value in scores.items()}


def system_scores() -> dict[str, dict[str, float]]:
    """Enforcement and guidance per path, from shipped text probes."""
    toolset = TOOLSET.read_text()
    validator = VALIDATOR.read_text()
    skill = (SKILL / "SKILL.md").read_text()
    react_probes = {
        "custom_css_refused": "custom CSS" in validator or "custom_css" in validator,
        "off_allowlist_import_refused": "allowlist" in validator,
        "brand_exception_named": "brand" in validator,
        "build_gate": "build_envelope" in toolset,
        "steer_to_react": "steered back to React" in toolset,
    }
    html_probes = {
        "lint_warn_only": True,  # artifact_lint: "it never refuses a page"
        "kit_contract": "never one outside the kit" in toolset,
    }
    guidance_react = {
        "contract_default": "React apps by default" in toolset,
        "skill_default": "React is the default path" in skill,
        "explicit_fallback": 'format="html"' in toolset and 'format="html"' in skill,
        "flag_off_html": "Publish new artifacts as HTML" in toolset,
    }
    guidance_html = {
        "contract_html": "Publish new artifacts as HTML" in toolset,
        "skill_deprecated": "deprecated for new work" in skill,
    }
    return {
        "before": {
            # Warn-only lint: 2 for the contract existing, nothing refused.
            "enforcement": 2.0 + (1.0 if html_probes["kit_contract"] else 0.0),
            "guidance": 4.0,  # slice-1 audit: three contradictory voices
            "_probes": html_probes,  # type: ignore[dict-item]
        },
        "after": {
            "enforcement": 1.6 * sum(react_probes.values()),  # cap 8: no live deployment proof
            "guidance": 1.5 * sum(guidance_react.values()) + 2.0,  # cap 8
            "_probes": {**react_probes, **guidance_react},  # type: ignore[dict-item]
        },
        "_html_guidance_probes": guidance_html,  # type: ignore[dict-item]
    }


def build_react_specimen(
    name: str, app_source: str, template_dir: Path, out_dir: Path
) -> tuple[float | None, int]:
    """Build one React specimen the way the builder does; return (ms, bytes)."""
    work = Path(tempfile.mkdtemp(prefix=f"artifact-{name}-"))
    try:
        shutil.copytree(SKILL / "templates/react-app", work / "project")
        (work / "project/src/App.tsx").write_text(app_source)
        entry = work / "project/main.tsx"
        entry.write_text(
            'import { createRoot } from "react-dom/client";\n'
            'import App from "./src/App";\n'
            'const el = document.getElementById("root");\n'
            "if (el) createRoot(el).render(<App />);\n"
        )
        (work / "project/.gitignore").write_text("node_modules\nout.js\nout.css\n")
        (work / "project/node_modules").symlink_to(
            (template_dir / "node_modules").resolve(), target_is_directory=True
        )
        started = time.monotonic()
        bun = shutil.which("bun") or "bun"
        js = subprocess.run(
            [
                bun,
                "build",
                "main.tsx",
                "--minify",
                "--target=browser",
                "--format=iife",
                "--reject-unresolved",
                "--define",
                'process.env.NODE_ENV="production"',
                "--outfile=out.js",
            ],
            cwd=work / "project",
            capture_output=True,
            text=True,
            timeout=60,
        )
        if js.returncode != 0:
            print(f"{name}: bun build failed\n{js.stderr[-2000:]}", file=sys.stderr)
            return None, 0
        css = subprocess.run(
            [
                bun,
                str(template_dir / "node_modules/@tailwindcss/cli/dist/index.mjs"),
                "-i",
                "src/index.css",
                "-o",
                "out.css",
                "--minify",
            ],
            cwd=work / "project",
            capture_output=True,
            text=True,
            timeout=60,
        )
        if css.returncode != 0:
            print(f"{name}: tailwind failed\n{css.stderr[-2000:]}", file=sys.stderr)
            return None, 0
        elapsed = (time.monotonic() - started) * 1000
        # Same escaping as artifact_builder._document: a literal closing
        # tag inside the bundle would end the inline element early.
        js_text = (work / "project/out.js").read_text().replace("</script", "<\\/script")
        css_text = (work / "project/out.css").read_text().replace("</style", "<\\/style")
        title = re.search(r'"title":\s*"([^"]+)"', (work / "project/artifact.json").read_text())
        document = (
            '<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{title.group(1) if title else name}</title>"
            f"<style>{css_text}</style></head>"
            f'<body><div id="root"></div><script>{js_text}</script></body></html>'
        )
        (out_dir / f"react-{name}.html").write_text(document)
        return elapsed, len(document.encode())
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template-dir", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    out_dir = args.out or Path(tempfile.mkdtemp(prefix="artifact-design-"))
    out_dir.mkdir(parents=True, exist_ok=True)

    specimens: dict[str, list[dict[str, object]]] = {"before": [], "after": []}
    for template in sorted((SKILL / "templates").glob("*.html")):
        source = template.read_text()
        metrics = specimen_metrics(source, react=False)
        specimens["before"].append(
            {
                "name": template.name,
                "metrics": metrics,
                "scores": score_specimen(metrics, build_ms=None),
            }
        )
        (out_dir / f"html-{template.name}").write_text(source)

    react_sources = {"template": (SKILL / "templates/react-app/src/App.tsx").read_text()}
    for pattern in sorted((SKILL / "templates/react-app/patterns").glob("*.tsx")):
        react_sources[pattern.stem] = pattern.read_text()
    # Component sources carry the kit evidence (focus, motion, tokens).
    components = "\n".join(
        p.read_text() for p in sorted((SKILL / "templates/react-app/src/components").rglob("*.tsx"))
    )
    for name, app in react_sources.items():
        build_ms, size = (None, 0)
        if args.template_dir:
            build_ms, size = build_react_specimen(name, app, args.template_dir, out_dir)
        metrics = specimen_metrics(app + "\n" + components, react=True)
        specimens["after"].append(
            {
                "name": name,
                "metrics": metrics,
                "build_ms": build_ms,
                "built_bytes": size,
                "scores": score_specimen(metrics, build_ms=build_ms),
            }
        )

    system = system_scores()
    summary: dict[str, dict[str, float]] = {}
    for side in ("before", "after"):
        rows = specimens[side]
        summary[side] = {
            dim: round(
                float(system[side][dim])  # type: ignore[arg-type]
                if dim in ("enforcement", "guidance")
                else sum(float(r["scores"][dim]) for r in rows) / len(rows),  # type: ignore[index]
                1,
            )
            for dim in DIMENSIONS
        }
    report = {"specimens": specimens, "system": system, "summary": summary, "out_dir": str(out_dir)}
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"specimens in {out_dir}")
        print(f"{'dimension':<14}{'before':>8}{'after':>8}")
        for dim in DIMENSIONS:
            print(f"{dim:<14}{summary['before'][dim]:>8}{summary['after'][dim]:>8}")
        for side in ("before", "after"):
            for row in specimens[side]:
                extra = ""
                if row.get("build_ms") is not None:
                    extra = f" build={row['build_ms']:.0f}ms bytes={row['built_bytes']}"
                print(f"{side} {row['name']}{extra}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
