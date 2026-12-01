"""screenstream, the run's recorder: the shared helper and this repo's policy.

The lifecycle is not here. Installing the pinned APK, granting the projection
app-op, starting and polling the activity, recording, finalising, pulling the
MP4 and its frame sidecar, stopping and restoring the phone all belong to
:class:`screenstream_client.run.Run` (pinned in
``tests/live/requirements.txt``). This module only adapts that helper to the
harness: it hands the helper the phone edge and the run folder, then turns the
helper's run index into the flags and the ``clock.txt`` the driver reads.

The recorder is one external app, not the phone edge. It knows nothing about
steps, claims or verdicts; :class:`harness.phone.Phone` keeps the phone's own
adb, gestures, dumps and the capture app. The helper does not weaken the pin:
it hashes the file before any device command, installs that exact file and
checks the installed ``versionName``. A different file is a different program.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import TextIO

from screenstream_client.run import (
    ACTIVITY,
    AUTHORITY,
    PACKAGE,
    Run,
    RunError,
)

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from harness import clock, evidence
else:
    from . import clock, evidence

# The capture app writes its first UI row while screenstream is still starting
# its encoder, so that instant can predate the first encoded frame. 1.3 s was
# measured on the XPLORE 2; the bound is generous but still rejects a base from
# another boot, a zero, or an instant after the recording ends.
RECORDER_STARTUP_SECONDS = 5.0

# The recorder release this harness records with. The helper's own default is
# the 0.4.0 APK it shipped with; the live run passes these two to ``Run``
# explicitly, and the helper hashes the file and re-reads the installed
# ``versionName`` before anything is recorded.
SCREENSTREAM_PKG = PACKAGE
SCREENSTREAM_ACTIVITY = ACTIVITY.split("/", 1)[1]
SCREENSTREAM_CONTROL = AUTHORITY
SCREENSTREAM_VERSION = "0.6.2"
SCREENSTREAM_SHA256 = (
    "7e579d9e6e14ba20e5ab898544121322529c95bf87b9eb1f74a2e9064e10f3f7"
)


class ScreenStreamError(RuntimeError):
    """screenstream could not be installed or started."""


class _PhoneRun(Run):
    """The helper's lifecycle over ``Phone``'s adb edge, not a second one.

    ``Run`` runs adb itself so a non-harness caller needs only a serial. The
    live run already has a phone edge with its own environment, timeout and
    result type, so this subclass routes the helper's commands through it. No
    start, stop, finalise or clock step is overridden.
    """

    def __init__(self, edge, **kwargs) -> None:
        self._edge = edge
        super().__init__(**kwargs)

    def _exec(self, *args: str) -> subprocess.CompletedProcess:
        done = self._edge(*args, timeout=max(10.0, self.timeout * 3))
        return subprocess.CompletedProcess(
            list(args), done.code, done.out, done.err
        )

    @property
    def timeline(self):
        """The sidecar rows the helper pulled and parsed, if it got that far."""
        return self._timeline


class Recorder:
    """One screenstream run through the shared helper and a run folder."""

    def __init__(
        self,
        *,
        serial: str,
        phone,
        artifacts: str | Path,
        env: dict[str, str],
    ) -> None:
        self.serial = serial
        self.phone = phone
        self.artifacts = Path(artifacts)
        self.env = env

        self.apk = Path(
            self.env.get("PHONE_SCREENSTREAM_APK")
            or Path(__file__).resolve().parents[3]
            / "build"
            / f"screenstream-{SCREENSTREAM_VERSION}.apk"
        )
        self.sha256 = (
            self.env.get("PHONE_SCREENSTREAM_SHA256") or SCREENSTREAM_SHA256
        ).lower()
        self.version = (
            self.env.get("PHONE_SCREENSTREAM_VERSION") or SCREENSTREAM_VERSION
        )
        self.keep = self.env.get("PHONE_SCREENSTREAM_KEEP", "0") == "1"
        try:
            self.timeout = float(
                self.env.get("PHONE_SCREENSTREAM_TIMEOUT", "20") or 20
            )
        except ValueError:
            self.timeout = 20.0
        try:
            self.interval = float(
                self.env.get("PHONE_SCREENSTREAM_POLL", "0.5") or 0.5
            )
        except ValueError:
            self.interval = 0.5
        if self.interval <= 0:
            self.interval = 0.5

        self.run: _PhoneRun | None = None
        self.before = False
        self.new = False
        self.touched = False
        self.started = False
        self.streaming = False
        self.recording = False
        self.appops = False
        self.remote = ""
        self.sidecar: Path | None = None
        self.frames: list[tuple[int, int, int]] = []
        self.from_ns = 0
        self.failed = ""
        self.recording_seconds: float | None = None
        self.clock_summary = ""
        self.clock_failed = False
        self.clock_error = ""

    def start(self, out: TextIO | None = None) -> None:
        """Start the pinned helper and hand it this run's phone and folder."""
        self.touched = True
        self.failed = ""
        self.from_ns = 0
        self.remote = ""
        self.sidecar = None
        self.frames = []
        self.recording_seconds = None
        self.clock_summary = ""
        self.clock_failed = False
        self.clock_error = ""
        self.run = _PhoneRun(
            edge=self.phone,
            out=self.artifacts,
            serial=self.serial,
            apk=self.apk,
            version=self.version,
            sha256=self.sha256,
            record=True,
            # The capture app owns the UI record in this repo, not
            # screenstream's optional accessibility service.
            ui_record=False,
            scale=2,
            timeout=self.timeout,
            poll=self.interval,
            uninstall=not self.keep,
        )
        try:
            self.run.start()
        except RunError as error:
            # The helper's own stop has already put the phone back; there is
            # nothing left for this adapter to undo.
            self.failed = str(error)
            self.touched = False
            raise ScreenStreamError(str(error)) from error
        self.started = True
        self.streaming = True
        self.recording = True
        self.appops = True
        self.before = bool(self.run._was_installed)
        self.new = bool(self.run._installed_by_us)
        if out is not None:
            print(
                f"capture: screenstream {self.version} started",
                file=out,
            )

    def stop(self) -> None:
        """Stop the helper, keep its run index and expose its sidecar rows."""
        if not self.touched or self.run is None:
            return
        failure = ""
        try:
            self.run.stop(raise_errors=False)
        except Exception as error:  # noqa: BLE001 - the clock still has to run
            failure = str(error)
        self.started = False
        self.streaming = False
        self.recording = False
        self.appops = False
        self.touched = False
        self.from_ns = int(self.run.recording_from_ns or 0)
        self.remote = str(getattr(self.run, "_remote_recording", "") or "")
        timeline = self.run.timeline
        if timeline is not None:
            self.sidecar = self.artifacts / "screen.frames.csv"
            self.frames = [
                (point.number, point.pts_ms, point.device_ns)
                for point in timeline.frames
            ]
        errors = list(self.run.run.get("errors") or [])
        if errors:
            failure = "; ".join(errors)
        elif timeline is None:
            failure = "the screenstream frame sidecar was not pulled"
        elif not self.frames:
            failure = (
                f"the screenstream frame sidecar at {self.sidecar} has no frames"
            )
        if failure:
            self.failed = failure
            print(f"screenstream: {failure}", file=sys.stderr)

    def _recording_seconds(self, recording: Path) -> float | None:
        """The recording's length from ffprobe, or None when it cannot be read."""
        if not recording.is_file():
            return None
        try:
            ffmpeg = clock.find_ffmpeg(self.env)
            ffprobe = clock.find_ffprobe(self.env, ffmpeg)
            duration = clock.probe_duration(ffprobe, recording)
        except clock.ClockError:
            return None
        try:
            return float(duration)
        except (TypeError, ValueError):
            return None

    def _known_device_ns(self, capture_dumps: bool) -> int | None:
        """One recorded instant on the phone's clock, if there is one."""
        def first(path: Path, column: int) -> int | None:
            if not path.is_file():
                return None
            for line in path.read_text(encoding="utf-8").splitlines():
                fields = line.split(",")
                if len(fields) > column and fields[column].strip().isdigit():
                    return int(fields[column].strip())
            return None

        found = first(self.artifacts / "actions.csv", 0)
        if found is not None:
            return found
        if capture_dumps:
            found = first(self.artifacts / "ui-index.csv", 1)
            if found is not None:
                return found
        return first(self.artifacts / evidence.INPUT, 0)

    def clock(self, capture_dumps: bool, out: TextIO | None = None) -> None:
        """Write this repo's ``clock.txt`` from the helper's exact base."""
        stream = out or sys.stdout
        from_ns = self.from_ns
        if from_ns <= 0:
            self.clock_failed = True
            self.clock_error = (
                "screenstream's final recording reply had no recording_from_ns"
            )
            print(f"clock: {self.clock_error}", file=stream)
            return
        recording = self.artifacts / "screen.mp4"
        seconds = self._recording_seconds(recording)
        if seconds is None or seconds <= 0:
            self.clock_failed = True
            self.clock_error = (
                f"the screenstream recording at {recording} has no frames"
            )
            print(f"clock: {self.clock_error}", file=stream)
            return
        self.recording_seconds = seconds
        # An instant the capture app put on the phone's clock has to land in
        # the recording; a base from another boot, or a zero, would not.
        known_ns = self._known_device_ns(capture_dumps)
        known_s = (known_ns - from_ns) / 1e9 if known_ns is not None else None
        if known_s is not None and not (
            -RECORDER_STARTUP_SECONDS <= known_s <= seconds
        ):
            self.clock_failed = True
            self.clock_error = (
                f"screenstream's recording_from_ns {from_ns} and its "
                f"{seconds:.3f} s recording do not contain {known_ns} "
                f"({known_s:+.3f} s)"
            )
            print(f"clock: {self.clock_error}", file=stream)
            return
        (self.artifacts / evidence.CLOCK).write_text(
            clock.exact_text(from_ns), encoding="utf-8"
        )
        self.clock_summary = f"screenstream recording_from_ns {from_ns}, 0 ppm"
        if known_s is not None:
            if known_s < 0:
                self.clock_summary += (
                    f"; {known_ns} is {-known_s:.3f} s before frame 0"
                )
            else:
                self.clock_summary += f"; {known_ns} is at +{known_s:.3f} s"
        print(f"clock: {self.clock_summary}", file=stream)
        print(
            "       so a device_ns in ui-index.csv, actions.csv or input.csv is",
            file=stream,
        )
        print(
            "       mapped by subtracting recording_from_ns; there is no fit",
            file=stream,
        )
