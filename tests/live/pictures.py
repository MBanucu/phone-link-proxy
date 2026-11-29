#!/usr/bin/env python3
"""The frames that explain a failed check, out of the run's own recording.

A failed run already leaves the phone's screen as `screen.mp4` and the phone's
clock tied into it (`clock.txt`), and every action and every capture stamped
with that clock. What it did not do was use them: a person looking at a failure
had to search the video by hand for the moment a check was decided. This takes
the failure notes the harness leaves (`failures.csv`: the check, the step, its
start, the check's instant and the step's end) and pulls the frames worth
looking at into the run's folder, named after what they show.

A failed check gets a fixed handful, not every action and capture in its step.
The seven it can have are the step's start and end, the last action at or
before the check's decision and the first action after it, the first capture
before the decision (the screen the check looked at) and the first capture
after it, and the decision instant itself:

    frame-<check>-step-start.png
    frame-<check>-action-3-before.png     # the last action at or before it
    frame-<check>-input-1-before.png      # typing is an action too
    frame-<check>-capture-2-after.png     # the screen the check looked at
    frame-<check>-capture-5-after.png     # the first capture after it
    frame-<check>-check.png               # the decision instant
    frame-<check>-step-end.png

The number in an action's or capture's name is its place in the step, so it is
the name the frame had when the whole step was planned: a step that took twenty
actions still names the one before the check `action-12-before`. That is the
bound — at most seven frames per failed check, however long the step ran, so one
failure does not decode the whole recording again.

The recording ships a frame sidecar, `screen.frames.csv`
(`number,pts_ms,device_ns`, one row per frame). When it is there, every instant
is mapped through it: `nearest_frame(rows, device_ns)` gives the frame's
`pts_ms`, and one `ffmpeg -ss <pts_ms/1000> -frames:v 1` extraction takes
exactly that frame — no `between()` sweep and no search for an instant near a
predicted second. A run recorded by an older app has no sidecar; then the
instants are mapped through `clock.txt` and extracted with the old windowed
pass, and a still screen still falls back to one seek per frame.

A frame "before" an action is a fraction of a second earlier, and one "after" a
capture a fraction later, because the instant an action is stamped is when the
phone took it and a capture is stamped when the screen had already changed.
Both are a setting: `--before`, `--after`.

    tests/live/pictures.py result-live/<run>            # writes the frames
    tests/live/pictures.py --plan result-live/<run>     # only what it would take

`--plan` prints `name,seconds` and needs no ffmpeg, which is what the hermetic
test covers. With a recording, ffmpeg is expected on the host
(PHONE_LIVE_FFMPEG overrides).
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from pictures_plan import (
    by_failure,
    nearest_frame,
    plan,
    read_clock,
    read_failures,
    read_sidecar,
    video_seconds,
)


def extract(
    ffmpeg: str, recording: Path, run: Path, frames: list[tuple[str, float]]
) -> list[tuple[str, float]]:
    """Write one failed check's frames, from one pass over its part of the video.

    A seek per frame decodes from the previous keyframe every time, and this
    phone's recordings are 1440x3200: 54 frames of one 16-second step took
    nearly two minutes that way. One pass selects the wanted instants together
    and writes them in order; the names go on afterwards. A still screen can
    leave a moment with no frame within a few milliseconds of it, and then the
    count does not match — those frames are pulled one at a time, which always
    finds the nearest one.
    """
    ordered = sorted(frames, key=lambda item: item[1])
    start = max(0.0, ordered[0][1] - 1.0)
    span = max(0.5, ordered[-1][1] - start + 1.0)
    # A window around each wanted instant, wide enough that a frame is in it
    # unless the screen was still, and narrow enough that the frames it does
    # find are the ones around that moment.
    eps = 0.10
    watch = "+".join(
        f"between(t,{seconds - start - eps:.3f},{seconds - start + eps:.3f})"
        for _, seconds in ordered
    )

    work = Path(tempfile.mkdtemp(prefix=".frames-", dir=run))
    missing = list(ordered)
    try:
        result = subprocess.run(
            [
                ffmpeg,
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "info",
                "-y",
                "-ss",
                f"{start:.3f}",
                "-i",
                str(recording),
                "-t",
                f"{span:.3f}",
                "-vf",
                f"select='{watch}',showinfo",
                "-fps_mode",
                "passthrough",
                "-q:v",
                "2",
                str(work / "%05d.png"),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        times = [
            float(found)
            for found in re.findall(r"pts_time:([0-9.]+)", result.stderr or "")
        ]
        made = sorted(work.glob("*.png"))
        if result.returncode == 0 and times and len(times) == len(made):
            # Each wanted moment takes the frame nearest its own instant, not
            # the first one the window happened to hold. A still screen leaves
            # a moment with no frame of its own, and that one is left for the
            # slow path rather than dragged from a different part of the step.
            placed = 0
            missing = []
            for name, seconds in ordered:
                relative = seconds - start
                best = min(range(len(times)), key=lambda i: abs(times[i] - relative))
                if abs(times[best] - relative) > 0.2:
                    missing.append((name, seconds))
                    continue
                shutil.copyfile(made[best], run / name)
                placed += 1
            if not placed:
                missing = list(ordered)
    finally:
        shutil.rmtree(work, ignore_errors=True)

    # The moments the pass could not place: a frame at a time, which is slower
    # but takes whatever the decoder lands on.
    for name, seconds in missing:
        frame = run / name
        result = subprocess.run(
            [
                ffmpeg,
                "-nostdin",
                "-loglevel",
                "error",
                "-y",
                "-ss",
                f"{seconds:.3f}",
                "-i",
                str(recording),
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(frame),
            ],
            check=False,
        )
        if result.returncode != 0 or not frame.exists():
            raise RuntimeError(f"no frame at {seconds:.3f}s ({name})")
    return ordered


def extract_exact(
    ffmpeg: str, recording: Path, run: Path, frames: list[tuple[str, float]]
) -> list[tuple[str, float]]:
    """Write one planned frame at a time, from the sidecar's own pts.

    The sidecar already says which frame each instant is, so there is nothing
    to search: one seek and one frame per name.
    """
    for name, seconds in frames:
        frame = run / name
        result = subprocess.run(
            [
                ffmpeg,
                "-nostdin",
                "-loglevel",
                "error",
                "-y",
                "-ss",
                f"{seconds:.3f}",
                "-i",
                str(recording),
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(frame),
            ],
            check=False,
        )
        if result.returncode != 0 or not frame.exists():
            raise RuntimeError(f"no frame at {seconds:.3f}s ({name})")
    return frames


def find_tool(name: str, override: str) -> str | None:
    if override:
        return override
    found = shutil.which(name)
    if found:
        return found
    system = Path("/run/current-system/sw/bin") / name
    if system.exists():
        return str(system)
    return None


def probe_duration(ffprobe: str, recording: Path) -> float | None:
    try:
        out = subprocess.run(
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
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    try:
        return float(out.stdout.strip().splitlines()[0])
    except (ValueError, IndexError):
        return None


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description="pull the frames that explain a failed check out of a run"
    )
    parser.add_argument("run", type=Path, help="result-live/<run>")
    parser.add_argument(
        "--plan",
        action="store_true",
        help="print name,seconds instead of writing frames",
    )
    parser.add_argument(
        "--before",
        type=float,
        default=float(os.environ.get("PHONE_LIVE_FRAME_BEFORE", "0.2")),
        help="seconds before an action its frame is taken",
    )
    parser.add_argument(
        "--after",
        type=float,
        default=float(os.environ.get("PHONE_LIVE_FRAME_AFTER", "0.2")),
        help="seconds after a capture its frame is taken",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        help="the recording's length, so a frame is not asked for past its end",
    )
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    run = args.run
    if not run.is_dir():
        print(f"no run folder: {run}", file=sys.stderr)
        return 2
    if not read_failures(run):
        if not args.quiet:
            print("no failed check: there is nothing to pull")
        return 0

    recording = run / "screen.mp4"
    rows = read_sidecar(run)
    duration = args.duration
    if not args.plan and recording.exists() and duration is None:
        ffprobe = find_tool("ffprobe", os.environ.get("PHONE_LIVE_FFPROBE", ""))
        if ffprobe:
            duration = probe_duration(ffprobe, recording)

    frames = list(plan(run, args.before, args.after, duration, rows))
    if args.plan:
        for name, seconds in frames:
            print(f"{name},{seconds:.3f}")
        return 0

    if not recording.exists():
        print(f"no recording at {recording}", file=sys.stderr)
        return 1
    ffmpeg = find_tool("ffmpeg", os.environ.get("PHONE_LIVE_FFMPEG", ""))
    if not ffmpeg:
        print("no ffmpeg: install it or set PHONE_LIVE_FFMPEG", file=sys.stderr)
        return 1
    for check, frames in by_failure(run, args.before, args.after, duration, rows):
        try:
            if rows is not None:
                written = extract_exact(ffmpeg, recording, run, frames)
            else:
                written = extract(ffmpeg, recording, run, frames)
        except RuntimeError as error:
            print(str(error), file=sys.stderr)
            return 1
        if not args.quiet:
            for frame, _ in sorted(written, key=lambda item: item[1]):
                print(run / frame)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
