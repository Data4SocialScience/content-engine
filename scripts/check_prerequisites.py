"""Verify external executables required by tests and offline workflows."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orchestrator.media_prerequisites import (  # noqa: E402
    MediaPrerequisiteError,
    require_media_tools,
)


def main() -> int:
    try:
        tools = require_media_tools()
    except MediaPrerequisiteError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    for name in ("ffmpeg", "ffprobe"):
        print(f"{name}_path={tools[name]['path']}")
        print(f"{name}_version={tools[name]['version']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
