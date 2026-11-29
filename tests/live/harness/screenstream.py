"""screenstream, the run's recorder: the pinned APK and its lifecycle.

The recorder is one external app, not the phone edge. It installs the release
APK, grants the projection app-op, starts the activity, polls the control
provider, finalises the recording and reads its frame sidecar and clock. It
receives the phone edge (``shell``, ``shell_result``, ``phone``, ``sleep``,
``package_version``, ``artifacts`` and ``env``) and knows nothing about steps,
claims or verdicts; :class:`harness.phone.Phone` keeps the phone's own adb,
gestures, dumps and the capture app.

The release is pinned by hash: a different file is a different program, and the
harness refuses to install one it was not written against.
"""

from __future__ import annotations

import csv
import hashlib
import os
import re
import sys
from pathlib import Path, PurePosixPath
from typing import TextIO

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from harness import clock, evidence
else:
    from . import clock, evidence

# screenstream is the run's recorder. Its release APK is pinned by hash: a
# different file is a different program, and the harness refuses to install one
# it was not written against.
SCREENSTREAM_PKG = "io.github.mbanucu.screenstream.app"
SCREENSTREAM_ACTIVITY = "io.github.mbanucu.screenstream.ScreenStreamActivity"
SCREENSTREAM_CONTROL = "content://io.github.mbanucu.screenstream.control"
SCREENSTREAM_SHA256 = (
    "525f6f39759dc0bc3048f1056410a897f02876a3cd7ff3c115e41cc1d6d92a8c"
)
SCREENSTREAM_VERSION = "0.4.0"


class ScreenStreamError(RuntimeError):
    """screenstream could not be installed or started."""


class Recorder:
    """One screenstream lifecycle over a phone edge and a run folder."""

    def __init__(
        self,
        *,
        shell,
        shell_result,
        phone,
        sleep,
        package_version,
        artifacts: str | os.PathLike[str],
        env: dict[str, str],
    ) -> None:
        self.shell = shell
        self.shell_result = shell_result
        self.phone = phone
        self.sleep = sleep
        self.package_version = package_version
        self.artifacts = Path(artifacts)
        self.env = env

        self.apk = Path(
            self.env.get("PHONE_SCREENSTREAM_APK")
            or Path(__file__).resolve().parents[3]
            / "build"
            / "screenstream-0.4.0.apk"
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

    def _package_installed(self, package: str) -> bool:
        result = self.shell_result("pm", "path", package)
        return result.code == 0 and "package:" in result.out

    def status(self) -> str:
        """One ``status`` answer from the control provider."""
        return self.shell(
            "content", "call", "--uri", SCREENSTREAM_CONTROL,
            "--method", "status",
        )

    def wait(self) -> str:
        """Poll ``status`` until it says streaming, or fail with its answer."""
        attempts = max(1, int(self.timeout / self.interval))
        last = ""
        for _ in range(attempts):
            last = self.status()
            if _bundle_field(last, "state") == "streaming":
                self.streaming = True
                return last
            self.sleep(self.interval)
        reason = (
            _bundle_field(last, "error")
            or _bundle_field(last, "state")
            or last.strip()
            or "no answer"
        )
        raise ScreenStreamError(
            "screenstream did not stream within "
            f"{self.timeout:g} s: {reason}"
        )

    def start(self, out: TextIO | None = None) -> None:
        """Install the pinned APK, grant the projection, start and record.

        Every step is checked and a failure raises :class:`ScreenStreamError`;
        there is no fallback to ``screenrecord``. The teardown in the
        ``except`` puts back whatever this had already changed.
        """
        if not self.apk.is_file():
            raise ScreenStreamError(
                f"screenstream is on but there is no APK at "
                f"{self.apk}; set PHONE_SCREENSTREAM_APK to "
                "screenstream-0.4.0.apk"
            )
        digest = _sha256(self.apk)
        if digest != self.sha256:
            raise ScreenStreamError(
                f"screenstream APK {self.apk} has sha256 {digest}, "
                f"the harness pins {self.sha256}"
            )
        self.touched = True
        self.from_ns = 0
        self.remote = ""
        self.sidecar = None
        self.frames = []
        self.recording_seconds = None
        try:
            self.before = self._package_installed(SCREENSTREAM_PKG)
            installed = self.phone("install", "-r", str(self.apk))
            if installed.code != 0:
                raise ScreenStreamError(
                    "screenstream did not install: "
                    f"{_result_text(installed)}"
                )
            self.new = not self.before
            version = self.package_version(SCREENSTREAM_PKG) or ""
            if version != self.version:
                raise ScreenStreamError(
                    "screenstream installed as version "
                    f"{version or 'unknown'}, the harness pins "
                    f"{self.version}"
                )
            # The app-op is what makes the projection grant unattended. It is
            # written immediately before the start, and both modes are put back
            # in the teardown because --uid writes the uid mode.
            self.appops = True
            self.shell(
                "appops", "set", "--uid", SCREENSTREAM_PKG,
                "PROJECT_MEDIA", "allow",
            )
            self.shell(
                "am", "start", "-n",
                f"{SCREENSTREAM_PKG}/{SCREENSTREAM_ACTIVITY}",
                "--ei", "port", "0", "--ei", "scale", "2",
            )
            self.started = True
            self.wait()
            recorded = self.shell_result(
                "content", "call", "--uri", SCREENSTREAM_CONTROL,
                "--method", "record",
            )
            if recorded.code != 0:
                raise ScreenStreamError(
                    "screenstream did not start recording: "
                    f"{_result_text(recorded)}"
                )
            self.recording = True
            if out is not None:
                print(
                    f"capture: screenstream {self.version} started",
                    file=out,
                )
        except Exception:
            self.stop(finalise=False)
            raise

    def finalise(self) -> None:
        """Finalise the recording, pull it and its frame sidecar to the run."""
        reply = self.shell(
            "content", "call", "--uri", SCREENSTREAM_CONTROL,
            "--method", "recording",
        )
        remote = _bundle_field(reply, "recording_file")
        from_ns = _bundle_field(reply, "recording_from_ns")
        if from_ns.isdigit():
            self.from_ns = int(from_ns)
        self.recording = False
        if not remote:
            raise ScreenStreamError(
                "screenstream did not say where the recording is: "
                f"{reply.strip() or 'no answer'}"
            )
        self.remote = remote
        pulled = self.phone(
            "pull", remote, str(self.artifacts / "screen.mp4")
        )
        if pulled.code != 0:
            raise ScreenStreamError(
                f"the screenstream recording did not pull: "
                f"{_result_text(pulled)}"
            )
        self._sidecar(remote)

    def _sidecar(self, remote: str) -> None:
        """Pull the frame sidecar beside the recording and read its rows.

        The sidecar is the recording with its last ``.mp4`` replaced by
        ``.frames.csv``; it is what maps a ``device_ns`` to the exact frame.
        A missing or malformed sidecar is a failure, because there is no
        honest fallback for "which frame was that".
        """
        remote_sidecar = str(PurePosixPath(remote).with_suffix(".frames.csv"))
        sidecar = self.artifacts / "screen.frames.csv"
        pulled = self.phone("pull", remote_sidecar, str(sidecar))
        if pulled.code != 0:
            raise ScreenStreamError(
                f"the screenstream frame sidecar did not pull "
                f"({remote_sidecar}): {_result_text(pulled)}"
            )
        try:
            with sidecar.open(newline="", encoding="utf-8") as handle:
                reader = csv.reader(handle)
                comments: dict[str, str] = {}
                rows = []
                header_seen = False
                for row in reader:
                    if not row or not any(field.strip() for field in row):
                        continue
                    first = row[0].strip()
                    if first.startswith("#"):
                        # 0.4.0 writes three of these before the column line:
                        # the timeline name, recording_from_ns and the timescale.
                        # Comments are allowed anywhere and carry no rows.
                        key, _, value = first[1:].strip().partition("=")
                        if value:
                            comments[key.strip()] = value.strip()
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
                    rows.append(
                        (int(row[0]), int(row[1]), int(row[2]))
                    )
                if not header_seen:
                    raise ValueError(
                        "no number,pts_ms,device_ns line"
                    )
        except (OSError, ValueError) as error:
            raise ScreenStreamError(
                f"the screenstream frame sidecar at {sidecar} is unreadable: "
                f"{error}"
            )
        # The rows and clock.txt must share a base, or every frame named from
        # them is off by the difference without anything saying so.
        declared = comments.get("recording_from_ns", "")
        if declared and self.from_ns:
            try:
                declared_ns = int(declared)
            except ValueError:
                raise ScreenStreamError(
                    "the screenstream frame sidecar says recording_from_ns="
                    f"{declared}, which is not a number"
                ) from None
            if declared_ns != self.from_ns:
                raise ScreenStreamError(
                    "the screenstream frame sidecar says recording_from_ns="
                    f"{declared}, the recording reply said "
                    f"{self.from_ns}"
                )
        if not rows:
            raise ScreenStreamError(
                f"the screenstream frame sidecar at {sidecar} has no frames"
            )
        self.sidecar = sidecar
        self.frames = rows

    def stop(self, *, finalise: bool = True) -> None:
        """Finalise, stop, restore both app-op modes and remove a new install."""
        if not self.touched:
            return
        failure = ""
        was_recording = self.recording
        if finalise and was_recording:
            try:
                self.finalise()
            except ScreenStreamError as error:
                failure = str(error)
        try:
            if (
                self.started
                or self.streaming
                or was_recording
            ):
                self.shell(
                    "content", "call", "--uri", SCREENSTREAM_CONTROL,
                    "--method", "stop",
                )
        finally:
            self.started = False
            self.streaming = False
            self.recording = False
            if self.appops:
                # --uid writes the uid mode, so both are reset explicitly.
                self.shell(
                    "appops", "set", SCREENSTREAM_PKG, "PROJECT_MEDIA",
                    "default",
                )
                self.shell(
                    "appops", "set", "--uid", SCREENSTREAM_PKG,
                    "PROJECT_MEDIA", "default",
                )
                self.appops = False
            if self.new and not self.keep:
                self.phone("uninstall", SCREENSTREAM_PKG)
                self.new = False
            self.touched = False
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
        """Write the exact clock from the final recording reply; no fit."""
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
        if known_s is not None and not 0 <= known_s <= seconds:
            self.clock_failed = True
            self.clock_error = (
                f"screenstream's recording_from_ns {from_ns} and its "
                f"{seconds:.3f} s recording do not contain {known_ns} "
                f"(+{known_s:.3f} s)"
            )
            print(f"clock: {self.clock_error}", file=stream)
            return
        (self.artifacts / evidence.CLOCK).write_text(
            clock.exact_text(from_ns), encoding="utf-8"
        )
        self.clock_summary = f"screenstream recording_from_ns {from_ns}, 0 ppm"
        if known_s is not None:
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


def _bundle_field(output: str, key: str) -> str:
    """One ``key=value`` field of a ``content call`` Bundle, or ``""``."""
    match = re.search(
        rf"(?<![\w.]){re.escape(key)}=([^,\]\}}\r\n]*)", output or ""
    )
    return match.group(1).strip() if match is not None else ""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _result_text(result) -> str:
    text = (result.out + result.err).strip()
    return text or f"exit {result.code}"
