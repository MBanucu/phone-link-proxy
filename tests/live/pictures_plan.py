"""The pure frame planner: which frames explain a failed check, and when.

Reads only the files a run leaves (`clock.txt`, `failures.csv`, `actions.csv`,
`input.csv`, `ui-index.csv`, `screen.frames.csv`): an instant becomes a
sidecar frame or a video second, and a failed check gets the bounded handful of
frames that bracket its decision. Nothing here runs ffmpeg or needs a phone;
`tests/live/pictures.py` is the extractor that writes the frames this plans.
"""

from __future__ import annotations

import csv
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
