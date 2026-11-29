"""The screenstream recorder: install, grant, start, record and clean up."""

from __future__ import annotations

import hashlib
import io

from . import support
import pictures

from harness import clock as clock_module
from harness import phone as phone_module

APK = b"screenstream 0.4.0\n"

SIDECAR = (
    "# screenstream frame timeline\n"
    "# recording_from_ns=1000000000\n"
    "# timescale=90000\n"
    "number,pts_ms,device_ns\n"
    "0,0,1000000000\n"
    "1,33,1033000000\n"
)


class ScreenStreamTest(support.Case):
    def make_phone(self, *, sha256: str | None = None, keep: bool = False):
        apk = self.sandbox.write_bytes("screenstream.apk", APK)
        env = dict(self.sandbox.env)
        env.update(
            {
                "PHONE_SCREENSTREAM_APK": str(apk),
                "PHONE_SCREENSTREAM_SHA256": sha256
                or hashlib.sha256(APK).hexdigest(),
                "PHONE_SCREENSTREAM_KEEP": "1" if keep else "0",
                "PHONE_SCREENSTREAM_TIMEOUT": "0",
            }
        )
        phone = phone_module.Phone(
            "SERIAL",
            self.sandbox.artifacts,
            env=env,
            sleep=lambda _seconds: None,
            now_ms=lambda: 123456,
        )
        # A live run keeps the capture service for the UI dumps; screenstream
        # only replaces the pixels.
        phone.capture_dumps = True
        # Pulling the sidecar is part of the finalise, so every started phone
        # has one; a test that wants it missing deletes this file.
        (self.sandbox.artifacts / "screen.frames.csv").write_text(
            SIDECAR, encoding="utf-8"
        )
        return phone

    def commands(self) -> list[str]:
        return self.sandbox.adb_shell_commands()

    def adb(self) -> list[list[str]]:
        return self.sandbox.adb_calls()

    def answer(self, **extra) -> None:
        # The test's own handlers come first: the stub takes the first match,
        # and a pre-existing install has to beat the default "not installed".
        handlers = list(extra.get("handlers", []))
        handlers.extend(
            [
                {
                    "match": "pm path io.github.mbanucu.screenstream.app",
                    "out": "",
                    "code": 1,
                },
                {"match": "install -r", "out": "Success\n"},
                {
                    "match": "dumpsys package io.github.mbanucu.screenstream.app",
                    "out": "versionName=0.4.0\n",
                },
            ]
        )
        self.sandbox.answer_adb(handlers)

    def streaming_handlers(self) -> list[dict]:
        return [
            {
                "match": "--method status",
                "out": "Result: Bundle[{state=streaming}]\n",
            },
            {
                "match": "--method record",
                "out": "Result: Bundle[{state=recording}]\n",
            },
        ]

    def index(self, commands: list[str], needle: str) -> int:
        return next(
            (i for i, command in enumerate(commands) if needle in command),
            -1,
        )

    def test_start_runs_the_ordered_sequence(self) -> None:
        self.answer(handlers=self.streaming_handlers())
        phone = self.make_phone()
        self.true(phone.start_capture(io.StringIO()), "screenstream started")
        commands = self.commands()
        wanted = [
            "pm path io.github.mbanucu.screenstream.app",
            "dumpsys package io.github.mbanucu.screenstream.app",
            "appops set --uid io.github.mbanucu.screenstream.app "
            "PROJECT_MEDIA allow",
            "am start -n io.github.mbanucu.screenstream.app/"
            "io.github.mbanucu.screenstream.ScreenStreamActivity "
            "--ei port 0 --ei scale 2",
            "content call --uri content://io.github.mbanucu.screenstream.control "
            "--method status",
            "content call --uri content://io.github.mbanucu.screenstream.control "
            "--method record",
        ]
        positions = [self.index(commands, needle) for needle in wanted]
        self.same(
            [-1 in positions, positions == sorted(positions)],
            [False, True],
            "each command ran, in the order the run depends on",
        )
        installs = [
            argv
            for argv in self.adb()
            if "install" in argv and "-r" in argv
        ]
        self.same(len(installs), 1, "one install -r")
        self.contains(
            " ".join(installs[0]), "screenstream.apk", "of the pinned APK"
        )
        self.true(phone.screenstream_recording, "the provider is recording")
        self.same(
            [phone.screenstream_before, phone.screenstream_new],
            [False, True],
            "a fresh install is marked as this run's",
        )

    def test_a_missing_apk_fails_before_any_command(self) -> None:
        phone = self.make_phone()
        phone.screenstream_apk = self.sandbox.root / "missing.apk"
        with self.assertRaises(phone_module.ScreenStreamError) as caught:
            phone.start_capture(io.StringIO())
        self.contains(str(caught.exception), "no APK", "it says the APK is missing")
        self.same(self.commands(), [], "nothing ran on the phone")

    def test_the_pin_is_0_4_0_and_its_default_apk(self) -> None:
        self.same(
            phone_module.SCREENSTREAM_VERSION,
            "0.4.0",
            "the harness pins the release with the sidecar",
        )
        self.same(
            phone_module.SCREENSTREAM_SHA256,
            "525f6f39759dc0bc3048f1056410a897f02876a3cd7ff3c115e41cc1d6d92a8c",
            "and its published sha256",
        )
        phone = phone_module.Phone(
            "SERIAL",
            self.sandbox.artifacts,
            env=dict(self.sandbox.env),
            sleep=lambda _seconds: None,
            now_ms=lambda: 123456,
        )
        self.same(
            phone.screenstream_apk.name,
            "screenstream-0.4.0.apk",
            "the default APK is the 0.4.0 one",
        )
        self.same(
            phone.screenstream_apk.parent.name,
            "build",
            "under the checkout's build folder",
        )

    def test_a_different_hash_is_refused(self) -> None:
        self.answer(handlers=self.streaming_handlers())
        phone = self.make_phone(sha256="0" * 64)
        with self.assertRaises(phone_module.ScreenStreamError) as caught:
            phone.start_capture(io.StringIO())
        self.contains(str(caught.exception), "sha256", "it says why")
        self.contains(str(caught.exception), "pins", "and what it pins")
        self.same(self.commands(), [], "nothing ran on the phone")
        self.same(
            [argv for argv in self.adb() if "install" in argv],
            [],
            "no install",
        )

    def test_a_wrong_version_is_refused_and_removed(self) -> None:
        self.sandbox.answer_adb(
            [
                {
                    "match": "pm path io.github.mbanucu.screenstream.app",
                    "out": "",
                    "code": 1,
                },
                {"match": "install -r", "out": "Success\n"},
                {
                    "match": "dumpsys package io.github.mbanucu.screenstream.app",
                    "out": "versionName=0.2.1\n",
                },
            ]
        )
        phone = self.make_phone()
        with self.assertRaises(phone_module.ScreenStreamError) as caught:
            phone.start_capture(io.StringIO())
        self.contains(str(caught.exception), "0.2.1", "it names what installed")
        self.contains(str(caught.exception), "0.4.0", "and what was pinned")
        self.same(
            "PROJECT_MEDIA allow" in "\n".join(self.commands()),
            False,
            "a refused version never gets the grant",
        )
        self.contains(
            "\n".join(" ".join(argv) for argv in self.adb()),
            "uninstall io.github.mbanucu.screenstream.app",
            "the app it just installed is removed",
        )

    def test_poll_timeout_names_the_provider_reason(self) -> None:
        self.answer(
            handlers=[
                {
                    "match": "--method status",
                    "out": "Result: Bundle[{code=0, data=state=idle\n"
                    "error=no projection\nframes=0\n}]\n",
                }
            ]
        )
        phone = self.make_phone()
        with self.assertRaises(phone_module.ScreenStreamError) as caught:
            phone.start_capture(io.StringIO())
        self.contains(str(caught.exception), "did not stream", "it times out")
        self.contains(str(caught.exception), "no projection", "with the reason")
        commands = "\n".join(self.commands())
        self.contains(
            commands,
            "content call --uri content://io.github.mbanucu.screenstream.control "
            "--method stop",
            "a provider that was started is stopped",
        )
        self.contains(
            commands,
            "appops set io.github.mbanucu.screenstream.app PROJECT_MEDIA default",
            "the package app-op goes back",
        )
        self.contains(
            commands,
            "appops set --uid io.github.mbanucu.screenstream.app "
            "PROJECT_MEDIA default",
            "and the uid app-op goes back",
        )
        self.contains(
            "\n".join(" ".join(argv) for argv in self.adb()),
            "uninstall io.github.mbanucu.screenstream.app",
            "and the new install is removed",
        )

    def test_poll_waits_for_a_later_streaming_answer(self) -> None:
        self.answer(
            handlers=[
                {
                    "match": "--method status",
                    "responses": [
                        {"out": "Result: Bundle[{state=starting}]\n"},
                        {"out": "Result: Bundle[{state=streaming}]\n"},
                    ],
                },
                {
                    "match": "--method record",
                    "out": "Result: Bundle[{state=recording}]\n",
                },
            ]
        )
        phone = self.make_phone()
        phone.screenstream_timeout = 1.0
        phone.screenstream_interval = 0.5
        self.true(phone.start_capture(io.StringIO()), "the second answer streams")
        self.same(
            len([c for c in self.commands() if "--method status" in c]),
            2,
            "one status per look",
        )

    def test_stop_finalises_pulls_and_restores_in_order(self) -> None:
        self.answer(
            handlers=[
                {
                    "match": "--method recording",
                    "out": "Result: Bundle[{recording_file=/sdcard/stream.mp4, "
                    "recording_from_ns=1000000000}]\n",
                },
                *self.streaming_handlers(),
            ]
        )
        phone = self.make_phone()
        self.true(phone.start_capture(io.StringIO()), "started")
        phone.stop_capture()
        commands = self.commands()
        finalise = self.index(commands, "--method recording")
        stop = self.index(commands, "--method stop")
        package_default = self.index(
            commands,
            "appops set io.github.mbanucu.screenstream.app PROJECT_MEDIA default",
        )
        uid_default = self.index(
            commands,
            "appops set --uid io.github.mbanucu.screenstream.app "
            "PROJECT_MEDIA default",
        )
        adb_text = "\n".join(" ".join(argv) for argv in self.adb())
        uninstall_at = adb_text.find(
            "uninstall io.github.mbanucu.screenstream.app"
        )
        self.same(
            [
                -1 in (finalise, stop, package_default, uid_default),
                uninstall_at >= 0,
            ],
            [False, True],
            "every cleanup command ran",
        )
        self.true(
            finalise < stop < package_default < uid_default,
            "recording, stop, then both app-op modes",
        )
        self.contains(
            adb_text,
            "pull /sdcard/stream.mp4",
            "the recording is pulled",
        )
        self.same(phone.screenstream_from_ns, 1_000_000_000, "its base is kept")
        self.same(phone.screenstream_appops, False, "no standing grant is left")

    def test_a_pre_existing_install_is_left_in_place(self) -> None:
        self.answer(
            handlers=[
                {
                    "match": "pm path io.github.mbanucu.screenstream.app",
                    "out": "package:/data/app/screenstream/base.apk\n",
                },
                {
                    "match": "--method recording",
                    "out": "Result: Bundle[{recording_file=/sdcard/stream.mp4, "
                    "recording_from_ns=1}]\n",
                },
                *self.streaming_handlers(),
            ]
        )
        phone = self.make_phone()
        self.true(phone.start_capture(io.StringIO()), "started")
        self.same(
            [phone.screenstream_before, phone.screenstream_new],
            [True, False],
            "the run knows the app was already there",
        )
        phone.stop_capture()
        self.same(
            [
                argv
                for argv in self.adb()
                if "uninstall" in argv
                and "io.github.mbanucu.screenstream.app" in argv
            ],
            [],
            "a daily app is not uninstalled",
        )

    def test_keep_leaves_a_new_install_in_place(self) -> None:
        self.answer(
            handlers=[
                {
                    "match": "--method recording",
                    "out": "Result: Bundle[{recording_file=/sdcard/stream.mp4, "
                    "recording_from_ns=1}]\n",
                },
                *self.streaming_handlers(),
            ]
        )
        phone = self.make_phone(keep=True)
        self.true(phone.start_capture(io.StringIO()), "started")
        phone.stop_capture()
        self.same(
            [
                argv
                for argv in self.adb()
                if "uninstall" in argv
                and "io.github.mbanucu.screenstream.app" in argv
            ],
            [],
            "PHONE_SCREENSTREAM_KEEP=1 leaves it",
        )
        self.contains(
            "\n".join(self.commands()),
            "appops set --uid io.github.mbanucu.screenstream.app "
            "PROJECT_MEDIA default",
            "the app-op still goes back",
        )

    def test_real_multiline_status_and_recording_are_read(self) -> None:
        self.sandbox.install_ffmpeg([], duration=10.0)
        self.answer(
            handlers=[
                {
                    "match": "--method status",
                    "out": "Result: Bundle[{code=0, data=state=streaming\n"
                    "port=38477\nwidth=720\nheight=1600\nframes=27\n"
                    "grant_route=appop\n}]\n",
                },
                {
                    "match": "--method recording",
                    "out": "Result: Bundle[{code=0, data=recording_file="
                    "/sdcard/stream.mp4\n"
                    "recording_from_ns=1700000000000000\n"
                    "recording_to_ns=1700000010000000\nframes=27\n}]\n",
                },
                {
                    "match": "--method record",
                    "out": "Result: Bundle[{code=0, data=state=recording\n"
                    "port=38477\nframes=0\n}]\n",
                },
            ]
        )
        phone = self.make_phone()
        (self.sandbox.artifacts / "screen.mp4").write_bytes(b"mp4")
        (self.sandbox.artifacts / "screen.frames.csv").write_text(
            "# screenstream frame timeline\n"
            "# recording_from_ns=1700000000000000\n"
            "# timescale=90000\n"
            "number,pts_ms,device_ns\n"
            "0,0,1700000000000000\n"
            "1,33,1700000033000000\n",
            encoding="utf-8",
        )
        self.true(
            phone.start_capture(io.StringIO()),
            "a multi-line streaming status starts the capture",
        )
        self.true(phone.screenstream_recording, "it is recording")
        phone.screenstream_finalise()
        self.same(
            phone.screenstream_remote,
            "/sdcard/stream.mp4",
            "the recording path stops at the newline",
        )
        self.same(
            phone.screenstream_from_ns,
            1_700_000_000_000_000,
            "and so does the base",
        )

    def test_the_sidecar_is_pulled_beside_the_recording(self) -> None:
        remote = (
            "/sdcard/Android/data/io.github.mbanucu.screenstream.app/files/"
            "screen-20260101-120000.mp4"
        )
        self.answer(
            handlers=[
                {
                    "match": "--method recording",
                    "out": f"Result: Bundle[{{recording_file={remote}, "
                    "recording_from_ns=1000000000}]\n",
                },
            ]
        )
        phone = self.make_phone()
        phone.screenstream_finalise()
        pulls = [
            " ".join(argv) for argv in self.adb() if "pull" in argv
        ]
        sidecar = remote.replace(".mp4", ".frames.csv")
        self.contains(
            "\n".join(pulls),
            f"pull {sidecar} {self.sandbox.artifacts / 'screen.frames.csv'}",
            "the sidecar is the recording with its last suffix replaced",
        )
        self.same(
            phone.screenstream_sidecar,
            self.sandbox.artifacts / "screen.frames.csv",
            "and lands next to the recording",
        )
        self.same(
            phone.screenstream_frames,
            [(0, 0, 1_000_000_000), (1, 33, 1_033_000_000)],
            "the rows are parsed and kept",
        )

    def test_a_sidecar_whose_rows_are_not_on_the_run_clock_fails(self) -> None:
        self.answer(
            handlers=[
                {
                    "match": "--method recording",
                    "out": "Result: Bundle[{recording_file=/sdcard/stream.mp4, "
                    "recording_from_ns=1000000000}]\n",
                },
            ]
        )
        phone = self.make_phone()
        (self.sandbox.artifacts / "screen.frames.csv").write_text(
            "# screenstream frame timeline\n"
            "# recording_from_ns=999\n"
            "# timescale=90000\n"
            "number,pts_ms,device_ns\n"
            "0,0,999000000\n",
            encoding="utf-8",
        )
        with self.assertRaises(phone_module.ScreenStreamError) as caught:
            phone.screenstream_finalise()
        self.contains(str(caught.exception), "recording_from_ns=999",
                      "names the sidecar's base")
        self.contains(str(caught.exception), "1000000000",
                      "and the recording reply's base")

    def test_a_comment_after_the_rows_is_not_a_frame(self) -> None:
        self.answer(
            handlers=[
                {
                    "match": "--method recording",
                    "out": "Result: Bundle[{recording_file=/sdcard/stream.mp4, "
                    "recording_from_ns=1000000000}]\n",
                },
            ]
        )
        phone = self.make_phone()
        (self.sandbox.artifacts / "screen.frames.csv").write_text(
            "# screenstream frame timeline\n"
            "number,pts_ms,device_ns\n"
            "0,0,1000000000\n"
            "# a trailing note\n",
            encoding="utf-8",
        )
        phone.screenstream_finalise()
        self.same(phone.screenstream_frames, [(0, 0, 1_000_000_000)],
                  "comments carry no rows")

    def test_a_missing_sidecar_fails_the_finalise(self) -> None:
        self.answer(
            handlers=[
                {
                    "match": "--method recording",
                    "out": "Result: Bundle[{recording_file=/sdcard/stream.mp4, "
                    "recording_from_ns=1000000000}]\n",
                },
                {
                    "match": "pull /sdcard/stream.frames.csv",
                    "out": "",
                    "err": "adb: error: failed to stat remote object\n",
                    "code": 1,
                },
            ]
        )
        phone = self.make_phone()
        (self.sandbox.artifacts / "screen.frames.csv").unlink()
        with self.assertRaises(phone_module.ScreenStreamError) as caught:
            phone.screenstream_finalise()
        self.contains(
            str(caught.exception),
            "frame sidecar did not pull",
            "a missing sidecar is a ScreenStreamError",
        )
        self.contains(
            str(caught.exception),
            "/sdcard/stream.frames.csv",
            "and names the remote path it asked for",
        )
        self.same(phone.screenstream_frames, [], "no rows are invented")

    def test_an_unreadable_sidecar_fails_the_finalise(self) -> None:
        self.answer(
            handlers=[
                {
                    "match": "--method recording",
                    "out": "Result: Bundle[{recording_file=/sdcard/stream.mp4, "
                    "recording_from_ns=1000000000}]\n",
                },
            ]
        )
        phone = self.make_phone()
        (self.sandbox.artifacts / "screen.frames.csv").write_text(
            "frame,time\n1,0\n", encoding="utf-8"
        )
        with self.assertRaises(phone_module.ScreenStreamError) as caught:
            phone.screenstream_finalise()
        self.contains(
            str(caught.exception),
            "sidecar",
            "a sidecar without the contract columns is not read",
        )
        self.contains(
            str(caught.exception), "unreadable", "and says it is unreadable"
        )

    def test_stop_without_a_start_touches_nothing(self) -> None:
        self.answer(handlers=self.streaming_handlers())
        phone = self.make_phone()
        phone.stop_capture()
        self.same(self.commands(), [], "an untouched run has nothing to undo")
        self.false(phone.clock_failed, "and no clock is invented")

    def test_capture_off_does_not_fail_a_screenstream_clock(self) -> None:
        phone = self.make_phone()
        phone.capture_enabled = False
        self.false(phone.start_capture(io.StringIO()), "capture is off")
        phone.stop_capture()
        self.same(self.commands(), [], "nothing runs on the phone")
        self.false(phone.clock_failed, "and there is no clock to fail")

    # -- the clock #95 writes from recording_from_ns --------------------

    def started_phone(
        self,
        reply: str,
        *,
        duration: float = 10.0,
        recording: bool = True,
        known_ns: int | None = None,
    ):
        self.sandbox.install_ffmpeg([], duration=duration)
        if known_ns is not None:
            self.sandbox.write(
                "result/actions.csv",
                "start_ns,end_ns,kind,detail\n"
                f"{known_ns},{known_ns + 1000000},tap,x\n",
            )
        self.answer(
            handlers=[
                {"match": "--method recording", "out": reply},
                *self.streaming_handlers(),
            ]
        )
        phone = self.make_phone()
        if recording:
            (self.sandbox.artifacts / "screen.mp4").write_bytes(b"mp4")
        self.true(phone.start_capture(io.StringIO()), "started")
        return phone

    def test_the_clock_is_the_recording_base_with_no_drift(self) -> None:
        phone = self.started_phone(
            "Result: Bundle[{recording_file=/sdcard/stream.mp4, "
            "recording_from_ns=1500000000}]\n",
            known_ns=1_750_000_000,
        )
        phone.stop_capture()
        self.false(phone.clock_failed, "the exact base is not a failed clock")
        self.same(
            self.text(self.sandbox.artifacts / "clock.txt"),
            "# the phone's clock in the recording, from screenstream's "
            "recording_from_ns\n"
            "# video_seconds = offset_s + drift * (device_ns - ref_ns) / 1e9\n"
            "ref_ns 0\n"
            "offset_s -1.500000000\n"
            "drift 1.000000000\n"
            "drift_ppm 0.0\n"
            "worst_edge_ms 0.0\n"
            "fit_ms 0.0\n"
            "edges 0\n",
            "clock.txt is the exact, zero-drift mapping",
        )
        clock = pictures.read_clock(self.sandbox.artifacts)
        self.same(clock, (0.0, -1.5, 1.0), "the consumers read ref, offset, scale")
        self.same(
            round(pictures.video_seconds(clock, 1_750_000_000), 9),
            0.25,
            "a device_ns lands on a frame by subtraction",
        )
        self.contains(
            phone.clock_summary, "1500000000", "the summary names the base"
        )
        self.contains(
            phone.clock_summary,
            "+0.250 s",
            "and a known action instant inside the recording",
        )
        commands = "\n".join(self.commands())
        self.same("FLASH" in commands, False, "no flash markers are painted")
        self.same(
            (self.sandbox.artifacts / "clock.csv").exists(),
            False,
            "and no flash edges are written",
        )

    def test_a_missing_recording_from_ns_fails_the_clock(self) -> None:
        phone = self.started_phone(
            "Result: Bundle[{recording_file=/sdcard/stream.mp4}]\n"
        )
        phone.stop_capture()
        self.true(phone.clock_failed, "a missing base is a failed clock")
        self.contains(
            phone.clock_error,
            "recording_from_ns",
            "the failure names the missing field",
        )
        self.same(
            (self.sandbox.artifacts / "clock.txt").exists(),
            False,
            "no clock.txt is invented from a fit",
        )

    def test_a_zero_recording_from_ns_fails_the_clock(self) -> None:
        phone = self.started_phone(
            "Result: Bundle[{recording_file=/sdcard/stream.mp4, "
            "recording_from_ns=0}]\n"
        )
        phone.stop_capture()
        self.true(phone.clock_failed, "zero is no base")
        self.contains(
            phone.clock_error, "recording_from_ns", "and says which field"
        )
        self.same(
            (self.sandbox.artifacts / "clock.txt").exists(),
            False,
            "no clock.txt is written",
        )

    def test_a_recording_with_no_frames_fails_the_clock(self) -> None:
        phone = self.started_phone(
            "Result: Bundle[{recording_file=/sdcard/stream.mp4, "
            "recording_from_ns=1000000000}]\n",
            duration=0.0,
        )
        phone.stop_capture()
        self.true(phone.clock_failed, "an empty recording is a failed clock")
        self.contains(phone.clock_error, "no frames", "and says why")
        self.same(
            (self.sandbox.artifacts / "clock.txt").exists(),
            False,
            "no clock.txt is written",
        )

    def test_a_base_that_does_not_reach_an_action_fails_the_clock(self) -> None:
        phone = self.started_phone(
            "Result: Bundle[{recording_file=/sdcard/stream.mp4, "
            "recording_from_ns=3000000000}]\n",
            duration=0.25,
            known_ns=3_500_000_000,
        )
        phone.stop_capture()
        self.true(phone.clock_failed, "a base past the action is a failed clock")
        self.contains(
            phone.clock_error,
            "do not contain",
            "the failure names the span and the instant",
        )
        self.same(
            (self.sandbox.artifacts / "clock.txt").exists(),
            False,
            "no clock.txt is written",
        )

    def test_a_missing_recording_file_fails_the_clock(self) -> None:
        phone = self.started_phone(
            "Result: Bundle[{recording_file=/sdcard/stream.mp4, "
            "recording_from_ns=1000000000}]\n",
            recording=False,
        )
        phone.stop_capture()
        self.true(phone.clock_failed, "no pulled file is a failed clock")
        self.contains(phone.clock_error, "no frames", "and says why")

    def test_screenstream_is_the_only_recorder_without_a_switch(self) -> None:
        self.answer(handlers=self.streaming_handlers())
        phone = self.make_phone()
        self.true(phone.start_capture(io.StringIO()), "the run started a capture")
        commands = "\n".join(self.commands())
        self.contains(
            commands,
            "content call --uri content://io.github.mbanucu.screenstream.control "
            "--method record",
            "screenstream records every run",
        )
        self.same("screenrecord" in commands, False, "screenrecord is gone")
        self.same(
            "org.phonelink.capture.FLASH" in commands,
            False,
            "and no flash markers are painted",
        )


class RecordingBoxTest(support.Case):
    """The recording's first box: a fragmented file plays from byte 0."""

    def box(self, kind: bytes, payload: bytes = b"", *, large: bool = False) -> bytes:
        if large:
            return (
                b"\x00\x00\x00\x01"
                + kind
                + (len(payload) + 16).to_bytes(8, "big")
                + payload
            )
        return (len(payload) + 8).to_bytes(4, "big") + kind + payload

    def test_a_fragmented_file_has_moov_after_ftyp(self) -> None:
        fragmented = (
            self.box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2avc1mp41")
            + self.box(b"moov", b"\x00" * 16)
            + self.box(b"moof", b"\x00" * 8)
            + self.box(b"mdat", b"\x00" * 8)
        )
        path = self.sandbox.write_bytes("fragmented.mp4", fragmented)
        self.same(
            clock_module.first_box_after_ftyp(path),
            "moov",
            "the index comes before the media data",
        )

    def test_a_64_bit_box_size_is_skipped(self) -> None:
        fragmented = (
            self.box(b"ftyp", b"isom", large=True)
            + self.box(b"moov", b"", large=True)
            + self.box(b"mdat", b"\x00" * 8)
        )
        path = self.sandbox.write_bytes("large.mp4", fragmented)
        self.same(
            clock_module.first_box_after_ftyp(path),
            "moov",
            "a largesize of 1 is read as an eight-byte size",
        )

    def test_a_moov_last_file_does_not_play_from_its_first_byte(self) -> None:
        moov_last = (
            self.box(b"ftyp", b"isom")
            + self.box(b"mdat", b"\x00" * 32)
            + self.box(b"moov", b"\x00" * 16)
        )
        path = self.sandbox.write_bytes("moov-last.mp4", moov_last)
        self.same(
            clock_module.first_box_after_ftyp(path),
            "mdat",
            "the media data comes first and the index is at the tail",
        )
        self.same(
            clock_module.first_box_after_ftyp(
                self.sandbox.root / "not-there.mp4"
            ),
            "",
            "an unreadable file has no first box",
        )
