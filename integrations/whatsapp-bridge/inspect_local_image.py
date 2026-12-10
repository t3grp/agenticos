"""Read-only preflight for an explicitly selected local Docker image ID.

This inspects one exact ID. It does not create, pull, tag, or remove images.
It is an operator preflight, not a substitute for source or runtime review.
"""

import re
import subprocess
import sys


def inspect_local_image(image_id: str) -> None:
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        raise ValueError("Invalid local image ID")
    try:
        result = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image_id],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError("Local image inspection failed") from None
    if result.stdout.strip() != image_id:
        raise ValueError("Local image identity mismatch")


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Supply one exact local image ID")
    try:
        inspect_local_image(sys.argv[1])
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    print("Local image identity confirmed")


if __name__ == "__main__":
    main()
