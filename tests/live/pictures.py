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
import csv
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


# How far inside the recording's end a frame is taken. `ffprobe` reports the
# container's duration, and `-ss <duration>` lands past the last frame the
# decoder can produce, so a step that runs to the end of a recording needs an
# instant that is decodable: one frame at 30 fps is 0.033 s, and 0.05 s leaves
# room for a last frame whose pts is a little short of the container's end.
END_MARGIN = 0.05


def read_clock(run: Path) -> tuple[float, float, float]:
    """clock.txt: video_seconds = offset + drift * (device_ns - ref) / 1e9."""
    values: dict[str, float] = {}
    try:
        for line in (run / "clock.txt").read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, _, value = line.partition(" ")
            values[key] = float(value)
    except (OSError, ValueError) as error:
        raise SystemExit(f"cannot read the clock mapping: {error}")
    try:
        return values["ref_ns"], values["offset_s"], values["drift"]
    except KeyError:
        raise SystemExit("clock.txt has no ref_ns/offset_s/drift")


def video_seconds(clock: tuple[float, float, float], device_ns: int) -> float:
    ref, offset, drift = clock
    return offset + drift * (device_ns - ref) / 1e9


def read_failures(run: Path) -> list[dict[str, str]]:
    path = run / "failures.csv"
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as handle:
        return [row for row in csv.DictReader(handle) if row.get("fail_ns")]


def read_events(run: Path, name: str) -> list[int]:
    """The instant of every row in an actions file, in file order."""
    path = run / name
    if not path.exists():
        return []
    stamps = []
    with path.open(newline="", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            field = line.split(",", 1)[0].strip()
            if field.isdigit():
                stamps.append(int(field))
    return stamps


def read_captures(run: Path) -> list[int]:
    """ui-index.csv: n, device_ns, wall_ms, trigger — the capture's instant."""
    path = run / "ui-index.csv"
    if not path.exists():
        return []
    stamps = []
    with path.open(newline="", encoding="utf-8", errors="replace") as handle:
        for row in csv.DictReader(handle):
            if row.get("device_ns", "").isdigit():
                stamps.append(int(row["device_ns"]))
    return stamps


def read_sidecar(run: Path) -> list[tuple[int, int, int]] | None:
    """screen.frames.csv: number, pts_ms, device_ns — one row per frame.

    ``None`` means the run has no sidecar (an older app); anything else that
    cannot be read is a failure, because the sidecar is what makes a frame
    exact.
    """
    path = run / "screen.frames.csv"
    if not path.exists():
        return None
    try:
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.reader(handle)
            rows = []
            header_seen = False
            for row in reader:
                if not row or not any(field.strip() for field in row):
                    continue
                if row[0].strip().startswith("#"):
                    # 0.4.0 puts three comments before the column line.
                    continue
                if not header_seen:
                    if [field.strip() for field in row] != [
                        "number",
                        "pts_ms",
                        "device_ns",
                    ]:
                        raise ValueError(
                            "header is " + ",".join(row) + ", wanted "
                            "number,pts_ms,device_ns"
                        )
                    header_seen = True
                    continue
                if len(row) != 3:
                    raise ValueError(
                        f"row has {len(row)} fields, wanted 3: "
                        + ",".join(row)
                    )
                rows.append((int(row[0]), int(row[1]), int(row[2])))
            if not header_seen:
                raise ValueError("no number,pts_ms,device_ns line")
    except (OSError, ValueError) as error:
        raise SystemExit(f"cannot read the frame sidecar: {error}")
    if not rows:
        raise SystemExit("the frame sidecar has no frames")
    return rows


def nearest_frame(rows: list[tuple[int, int, int]], device_ns: int) -> int:
    """The pts_ms of the row whose device_ns is nearest, clamped at the ends.

    An instant past the last row takes the last frame, and one before the first
    takes the first; a tie takes the earlier row.
    """
    if not rows:
        raise ValueError("no frames")
    return min(rows, key=lambda row: abs(row[2] - device_ns))[1]


def plan(
    run: Path,
    before: float,
    after: float,
    duration: float | None,
    rows: list[tuple[int, int, int]] | None = None,
):
    """Every frame, flattened, in the order the run would take them."""
    for check, frames in by_failure(run, before, after, duration, rows):
        for name, seconds in frames:
            yield name, seconds


def by_failure(
    run: Path,
    before: float,
    after: float,
    duration: float | None,
    rows: list[tuple[int, int, int]] | None = None,
):
    """Per failed check: the frames that explain it, named after what they show."""
    clock = read_clock(run)
    # With a sidecar an instant is a device_ns, and the row nearest it names
    # the frame. Without one it is the old clock mapping and a video second.
    before_ns = int(round(before * 1e9))
    after_ns = int(round(after * 1e9))

    def at(stamp: int) -> float:
        if rows is not None:
            return nearest_frame(rows, stamp) / 1000
        return video_seconds(clock, stamp)

    def earlier(stamp: int) -> float:
        if rows is not None:
            return nearest_frame(rows, stamp - before_ns) / 1000
        return video_seconds(clock, stamp) - before

    def later(stamp: int) -> float:
        if rows is not None:
            return nearest_frame(rows, stamp + after_ns) / 1000
        return video_seconds(clock, stamp) + after

    events = [("action", stamp) for stamp in read_events(run, "actions.csv")]
    # Typing goes through `input` and is in a file of its own; it is an action
    # the harness took, so it gets a frame too.
    events += [("input", stamp) for stamp in read_events(run, "input.csv")]
    events.sort(key=lambda item: item[1])
    captures = sorted(read_captures(run))

    for failure in read_failures(run):
        check = failure["check"]
        start = int(failure.get("start_ns") or 0)
        decided = int(failure["fail_ns"])
        end = int(failure.get("end_ns") or decided)
        if start <= 0:
            start = decided

        # Rank the step's actions and captures as the whole-step plan did, so a
        # kept frame keeps the name it has always had, then take only the ones
        # that bracket the decision.
        last_action = None
        next_action = None
        counters: dict[str, int] = {}
        for kind, stamp in events:
            if stamp < start or stamp > end:
                continue
            counters[kind] = counters.get(kind, 0) + 1
            name = f"{kind}-{counters[kind]}-before"
            if stamp <= decided:
                last_action = (name, earlier(stamp))
            elif next_action is None:
                next_action = (name, earlier(stamp))

        screen_before = None
        screen_after = None
        capture = 0
        for stamp in captures:
            if stamp < start or stamp > end:
                continue
            capture += 1
            name = f"capture-{capture}-after"
            if stamp < decided and screen_before is None:
                screen_before = (name, later(stamp))
            elif stamp > decided and screen_after is None:
                screen_after = (name, later(stamp))

        offsets: list[tuple[str, float]] = [("step-start", at(start))]
        for item in (last_action, next_action, screen_before, screen_after):
            if item is not None:
                offsets.append(item)
        offsets.append(("check", at(decided)))
        offsets.append(("step-end", at(end)))
        frames = []
        for name, seconds in offsets:
            # A frame is never asked for before the recording begins, nor at or
            # past its end: clamp into the file, not onto its boundary.
            if duration is not None:
                seconds = min(seconds, max(0.0, duration - END_MARGIN))
            if seconds < 0:
                seconds = 0.0
            frames.append((f"frame-{check}-{name}.png", seconds))
        yield check, frames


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
