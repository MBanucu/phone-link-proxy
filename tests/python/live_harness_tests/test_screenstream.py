"""The opt-in screenstream recorder: install, grant, start, record and clean up."""

from __future__ import annotations

import hashlib
import io

from . import support
from harness import phone as phone_module

APK = b"screenstream 0.3.0\n"


class ScreenStreamTest(support.Case):
    def make_phone(self, *, sha256: str | None = None, keep: bool = False):
        apk = self.sandbox.write_bytes("screenstream.apk", APK)
        env = dict(self.sandbox.env)
        env.update(
            {
                "PHONE_LIVE_SCREENSTREAM": "1",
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
                    "out": "versionName=0.3.0\n",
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
            phone.screenrecord_pid, "screenstream", "the run knows it records"
        )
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
        self.contains(str(caught.exception), "0.3.0", "and what was pinned")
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
                    "out": "Result: Bundle[{state=idle, "
                    "error=no projection}]\n",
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

    def test_stop_without_a_start_touches_nothing(self) -> None:
        self.answer(handlers=self.streaming_handlers())
        phone = self.make_phone()
        phone.capture_dumps = False
        phone.stop_capture()
        self.same(self.commands(), [], "an untouched run has nothing to undo")
