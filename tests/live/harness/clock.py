#!/usr/bin/env python3
"""The recording's length, for the exact screenstream clock.

screenstream's final recording reply carries ``recording_from_ns``; that base is
the whole mapping from the phone's clock to the video, so there is no fit to
make. What the harness still needs from ffprobe is the recording's duration: an
instant the phone wrote down has to land inside the pulled file, and the run
claims the file is a complete MP4.

ffmpeg and ffprobe are looked up as before: ``PHONE_LIVE_FFMPEG`` and
``PHONE_LIVE_FFPROBE``, then ``PATH``, then ``/run/current-system/sw/bin``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path


class ClockError(RuntimeError):
    """ffmpeg or ffprobe cannot be found."""


def find_ffmpeg(env: dict[str, str]) -> str:
    ffmpeg = env.get("PHONE_LIVE_FFMPEG") or ""
    if not ffmpeg:
        ffmpeg = shutil.which("ffmpeg", path=env.get("PATH")) or ""
    if not ffmpeg and os.access("/run/current-system/sw/bin/ffmpeg", os.X_OK):
        ffmpeg = "/run/current-system/sw/bin/ffmpeg"
    if not ffmpeg:
        raise ClockError(
            "no ffmpeg: install it, set PHONE_LIVE_FFMPEG, or use "
            "nix-shell -p ffmpeg"
        )
    return ffmpeg


def find_ffprobe(env: dict[str, str], ffmpeg: str) -> str:
    ffprobe = env.get("PHONE_LIVE_FFPROBE") or ""
    if not ffprobe:
        ffprobe = shutil.which("ffprobe", path=env.get("PATH")) or ""
    if not ffprobe and os.access(
        "/run/current-system/sw/bin/ffprobe", os.X_OK
    ):
        ffprobe = "/run/current-system/sw/bin/ffprobe"
    if not ffprobe:
        ffprobe = os.path.join(os.path.dirname(ffmpeg), "ffprobe")
    if not os.access(ffprobe, os.X_OK):
        raise ClockError(f"no ffprobe next to {ffmpeg}")
    return ffprobe


def probe_duration(ffprobe: str, recording: Path) -> str:
    """The first line of ffprobe's duration, or "" when it could not read it."""
    try:
        done = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "csv=p=0",
                str(recording),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
    except OSError:
        return ""
    lines = done.stdout.splitlines()
    return lines[0] if lines else ""


def exact_text(recording_from_ns: int) -> str:
    """``clock.txt`` from screenstream's base, in the fitted file's shape."""
    offset = format(-recording_from_ns / 1e9, ".9f")
    return (
        "# the phone's clock in the recording, from screenstream's "
        "recording_from_ns\n"
        "# video_seconds = offset_s + drift * (device_ns - ref_ns) / 1e9\n"
        "ref_ns 0\n"
        f"offset_s {offset}\n"
        "drift 1.000000000\n"
        "drift_ppm 0.0\n"
        "worst_edge_ms 0.0\n"
        "fit_ms 0.0\n"
        "edges 0\n"
    )
