"""Build fresh public help and fail its complete audit before Next can consume it."""

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build(site: Path, report: Path) -> None:
    subprocess.run(
        [
            sys.executable,
            "-m",
            "mkdocs",
            "build",
            "--strict",
            "--clean",
            "--config-file",
            str(ROOT / "mkdocs.yml"),
            "--site-dir",
            str(site.resolve()),
        ],
        cwd=ROOT,
        check=True,
    )
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/check_help_links.py"),
            str(site.resolve()),
            "--flat-aliases",
            "--report",
            str(report.resolve()),
        ],
        cwd=ROOT,
        check=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site-dir", type=Path, default=ROOT / "frontend/public/help")
    parser.add_argument("--report", type=Path, default=ROOT / "build/help-links.json")
    args = parser.parse_args()
    build(args.site_dir, args.report)


if __name__ == "__main__":
    main()
