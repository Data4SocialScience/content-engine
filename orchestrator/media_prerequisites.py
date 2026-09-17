"""Fail-fast checks for the external FFmpeg command-line tools."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


WINDOWS_SETUP = """Windows setup:
  1. Install FFmpeg, for example: winget install --id Gyan.FFmpeg -e
  2. Open a new PowerShell session after installation.
  3. Verify both commands resolve: Get-Command ffmpeg, ffprobe
If FFmpeg was unpacked manually, add its bin directory to your user PATH.
This repository does not bundle FFmpeg binaries."""


class MediaPrerequisiteError(RuntimeError):
    """Raised when ffmpeg or ffprobe is absent or unusable."""


def require_media_tools() -> dict[str, dict[str, str]]:
    """Return resolved executable details or raise with Windows instructions."""
    resolved: dict[str, dict[str, str]] = {}
    missing: list[str] = []

    for executable in ("ffmpeg", "ffprobe"):
        path = shutil.which(executable)
        if path is None:
            missing.append(executable)
            continue
        absolute_path = str(Path(path).resolve())
        try:
            result = subprocess.run(
                [absolute_path, "-version"],
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise MediaPrerequisiteError(
                f"Could not execute {executable} at {absolute_path}: {exc}\n"
                f"{WINDOWS_SETUP}"
            ) from exc
        if result.returncode != 0 or not result.stdout.strip():
            detail = result.stderr.strip() or "no version output"
            raise MediaPrerequisiteError(
                f"{executable} at {absolute_path} is not usable: {detail}\n"
                f"{WINDOWS_SETUP}"
            )
        resolved[executable] = {
            "path": absolute_path,
            "version": result.stdout.splitlines()[0],
        }

    if missing:
        raise MediaPrerequisiteError(
            f"Missing required media tools on PATH: {', '.join(missing)}.\n"
            f"{WINDOWS_SETUP}"
        )
    return resolved
