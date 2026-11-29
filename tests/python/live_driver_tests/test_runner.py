"""The run's own logic: verdict rows, timings, settings, plan and cleanup.

Everything here drives a ``FakePhone``: no adb, no uiautomator, no recording.
The claims are the real ones from ``live.steps``, so a broken claim is proven
to print the expected and actual values rather than a bare ``FAIL``.
"""

from __future__ import annotations

import base64
import csv
import io
import unittest
from unittest import mock

from ..live_harness_tests import fixtures, support
from harness import evidence
from live import runner as runner_module
from live.runner import Driver, Paths, build_plan
from live.steps import Step, step_header_warning, step_new_proxy, step_stop
from .fake import FakePhone


def driver_for(
    case: support.Case,
    *,
    only: str = "",
    env: dict[str, str] | None = None,
    phone: FakePhone | None = None,
    out: io.StringIO | None = None,
) -> Driver:
    root = case.sandbox.root
    # The pulled recording: ftyp then moov, a fragmented MP4 from the 0.4.0
    # pin, so the recording's own claim has something honest to read.
    (case.sandbox.artifacts / "screen.mp4").write_bytes(
        b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2"
        b"\x00\x00\x00\x10moov" + b"\x00" * 8
    )
    environment = {
        "PATH": case.sandbox.env["PATH"],
        "PHONE_LIVE_ETA": "0",
        "PHONE_LIVE_ARTIFACTS": str(case.sandbox.artifacts),
        **(env or {}),
    }
    driver = Driver(
        env=environment,
        root=root,
        only=only,
        run_id="20261128T120000Z",
        artifacts=case.sandbox.artifacts,
        phone=phone or FakePhone(),
        serial="SERIAL",
        out=out or io.StringIO(),
        now_ms=lambda: 1000,
        sleep=lambda _seconds: None,
    )
    driver.open_evidence()
    return driver


class VerdictTest(support.Case):
    def test_a_check_row_keeps_the_shells_eight_columns(self) -> None:
        driver = driver_for(self)
        driver.step("panel")
        driver.expect("the panel opens", True, False)
        driver.flush_step()
        rows = list(
            csv.reader(self.text(driver.paths.checks).splitlines())
        )
        self.same(
            rows[0],
            evidence.CHECKS_HEADER.split(","),
            "checks.csv keeps its header",
        )
        row = rows[1]
        self.same(row[:3], ["20261128T120000Z", "panel", "fail"], "the run, step and verdict")
        self.contains(row[3], "tests/python/live_driver_tests/test_runner.py", "the file")
        self.same(row[4].isdigit(), True, "the line is a number")
        self.same(row[5], "test_a_check_row_keeps_the_shells_eight_columns", "the function")
        self.same(row[6].isdigit(), True, "the decision is a millisecond stamp")
        self.same(row[7], "the panel opens", "the claim, unquoted by the reader")

    def test_a_broken_claim_prints_expected_and_actual(self) -> None:
        stream = io.StringIO()
        driver = driver_for(self, out=stream)
        driver.step("panel")
        passed = driver.expect("the panel opens", True, False)
        self.same(passed, False, "the claim failed")
        output = stream.getvalue()
        self.contains(output, "FAIL the panel opens", "the FAIL line names the claim")
        self.contains(output, "  expected: true", "the expected value is printed")
        self.contains(output, "  actual: false", "the actual value is printed")

    def test_a_bare_fail_still_says_what_was_expected(self) -> None:
        stream = io.StringIO()
        driver = driver_for(self, out=stream)
        driver.step("card toggle")
        driver.fail("the list is reachable")
        output = stream.getvalue()
        self.contains(output, "FAIL the list is reachable", "the claim is named")
        self.contains(output, "  expected: the claim to hold", "expected is never empty")
        self.contains(output, "  actual: it did not", "actual is never empty")

    def test_counts_belong_to_the_step_and_the_run(self) -> None:
        driver = driver_for(self)
        driver.step("panel")
        driver.expect("the panel opens", True, True)
        driver.expect("the panel opens on the list of proxies", True, False)
        self.same((driver.passed, driver.failed), (1, 1), "the run counts both")
        self.same((driver.step_pass, driver.step_fail), (1, 1), "the step counts both")

    def test_a_failed_step_times_as_failed(self) -> None:
        clock = [1000]
        driver = Driver(
            env={"PHONE_LIVE_ETA": "0"},
            root=self.sandbox.root,
            run_id="20261128T120000Z",
            artifacts=self.sandbox.artifacts,
            phone=FakePhone(),
            serial="SERIAL",
            out=io.StringIO(),
            now_ms=lambda: clock[0],
            sleep=lambda _seconds: None,
        )
        driver.open_evidence()
        driver.step("panel")
        clock[0] = 3000
        driver.expect("the panel opens", True, False)
        clock[0] = 4000
        driver.flush_step()
        rows = list(csv.reader(self.text(driver.paths.timings).splitlines()))
        self.same(
            rows[1],
            ["20261128T120000Z", "panel", "3.0", "0", "1", "failed"],
            "one row per step, with its seconds and verdict",
        )

    def test_stop_claims_pass_and_fail_with_the_real_step(self) -> None:
        phone = FakePhone()
        phone.foreground = True
        stream = io.StringIO()
        driver = driver_for(self, phone=phone, out=stream)
        driver.port_closed = lambda: True  # no curl in a hermetic test
        driver.step("stop")
        step_stop(driver)
        output = stream.getvalue()
        self.contains(output, "FAIL stop leaves no service", "the broken claim is named")
        self.contains(output, "  expected: false", "the expected value")
        self.contains(output, "  actual: true", "the actual value")
        self.contains(output, "PASS the port is closed after stop", "the other claim passes")

        phone.foreground = False
        stream = io.StringIO()
        driver = driver_for(self, phone=phone, out=stream)
        driver.port_closed = lambda: True
        driver.step("stop")
        step_stop(driver)
        output = stream.getvalue()
        self.contains(output, "PASS stop leaves no service", "a stopped service passes")
        self.same("FAIL" in output, False, "a green step has no FAIL")


class ClockPhone(FakePhone):
    """A phone with a recording and a clock that moves with each reading."""

    def __init__(self) -> None:
        super().__init__()
        self.screenstream_recording = True
        self.clock = 10_000_000_000

    def device_ns(self) -> int:
        self.clock += 1_000_000_000
        return self.clock


class RunLoopTest(support.Case):
    def test_a_full_run_names_its_steps_in_every_evidence_file(self) -> None:
        phone = ClockPhone()
        stream = io.StringIO()
        driver = driver_for(self, phone=phone, out=stream)

        def passing(d: Driver) -> None:
            d.expect("the first step passes", True, True)

        def failing(d: Driver) -> None:
            d.expect("the second step fails", True, False)

        table = [
            Step("passing", passing, ("the first step passes",)),
            Step("failing", failing, ("the second step fails",)),
        ]
        with mock.patch.object(runner_module, "STEPS", table):
            driver.run()
        driver.flush_step()

        checks = list(csv.reader(self.text(driver.paths.checks).splitlines()))
        self.same(
            [row[1] for row in checks[1:]],
            ["passing", "failing"],
            "each check carries the step that made it",
        )
        self.same(
            [row[2] for row in checks[1:]],
            ["pass", "fail"],
            "the verdicts are the steps' own",
        )

        failures = list(csv.reader(self.text(driver.paths.failures).splitlines()))
        self.same(len(failures), 2, "one failed check leaves one failure row")
        failure = failures[1]
        self.same(failure[:2], ["1", "failing"], "the row names the failing step")
        start_ns, fail_ns, end_ns = (int(value) for value in failure[2:])
        self.true(start_ns > 0, "the row starts at the step's phone clock")
        self.true(fail_ns > start_ns, "the failure is inside the step")
        self.true(end_ns >= fail_ns, "the flush ends at or after the failure")

        timings = list(csv.reader(self.text(driver.paths.timings).splitlines()))
        self.same(
            [row[1] for row in timings[1:]],
            ["passing", "failing"],
            "one timing row per step, in run order",
        )
        self.same(
            [row[-1] for row in timings[1:]],
            ["ok", "failed"],
            "each timing row keeps its own verdict",
        )

        output = stream.getvalue()
        self.contains(output, "== passing", "the log names the passing step")
        self.contains(output, "== failing", "the log names the failing step")

    def test_a_filtered_run_names_the_preamble_then_the_step_itself(self) -> None:
        phone = ClockPhone()
        driver = driver_for(self, only="target", phone=phone)

        def target(d: Driver) -> None:
            d.expect("the target passes", True, True)

        table = [
            Step("install", lambda d: None, ()),
            Step("target", target, ("the target passes",)),
        ]
        with mock.patch.object(runner_module, "STEPS", table), mock.patch.object(
            runner_module, "preamble", lambda d: d.step("preamble")
        ):
            driver.run()
        driver.flush_step()

        timings = list(csv.reader(self.text(driver.paths.timings).splitlines()))
        self.same(
            [row[1] for row in timings[1:]],
            ["install", "preamble", "target"],
            "the preamble is its own row, then the step asked for",
        )
        checks = list(csv.reader(self.text(driver.paths.checks).splitlines()))
        self.same(
            [row[1] for row in checks[1:]],
            ["target"],
            "the preamble's name does not stay on the selected step's checks",
        )


class RestartPhone(FakePhone):
    """A service that is up or down, and answers its dump accordingly."""

    def __init__(self) -> None:
        super().__init__()
        self.running = True

    def shell(self, *args) -> str:
        key = " ".join(str(argument) for argument in args)
        self.calls.append(key)
        if key.startswith("am start-foreground-service"):
            # The stop and the start are the service's own state, so the next
            # dump reports what the command asked for.
            self.running = "action.START" in key
        elif key.startswith("dumpsys activity service"):
            return "" if self.running else (
                "No services match: " + self.service + "\nUse -h for help.\n"
            )
        return ""


class StartAppTest(support.Case):
    def test_start_app_settles_the_stop_before_it_starts(self) -> None:
        # The tile step's start_app follows a click that left a proxy running.
        # `am` does not wait for the stopped service to go away, and a start
        # issued in between is lost with it (run 20261129T115815Z).
        phone = RestartPhone()
        self.true(phone.running, "the previous click left the service up")
        driver = driver_for(self, phone=phone)
        driver.start_app("--es", "ssid", "PhoneLink")
        calls = phone.calls
        self.contains(calls[0], "action.STOP", "the replace stops first")
        self.true(
            calls[1].startswith("dumpsys activity service"),
            "and waits until its dump says it is gone: %s" % calls[1],
        )
        self.contains(calls[2], "action.START", "only then does it start")
        self.contains(calls[2], "--es ssid PhoneLink", "with the step's extras")
        self.true(
            calls[3].startswith("dumpsys activity service"),
            "and waits until the service answers: %s" % calls[3],
        )
        self.true(phone.running, "the service is up when start_app returns")

    def test_start_app_returns_when_the_start_does_not_take(self) -> None:
        class DeadPhone(RestartPhone):
            def shell(self, *args) -> str:
                key = " ".join(str(argument) for argument in args)
                self.calls.append(key)
                if key.startswith("am start-foreground-service"):
                    self.running = False
                elif key.startswith("dumpsys activity service"):
                    return "No services match: " + self.service + "\n"
                return ""

        phone = DeadPhone()
        driver = driver_for(self, phone=phone)
        with mock.patch("live.runner.time.monotonic", side_effect=_clock()):
            driver.start_app()
        self.false(phone.running, "a start that never takes is not a hang")
        self.true(
            any("action.START" in call for call in phone.calls),
            "the start was still issued",
        )


def _clock():
    """A monotonic clock that jumps a second on every reading."""
    now = [0.0]

    def reading() -> float:
        now[0] += 1.0
        return now[0]

    return reading


class HeaderWarningPhone(FakePhone):
    """A phone whose app dialog and system-window look the tests can script."""

    def __init__(
        self,
        *,
        dialog: bool = True,
        text: bool = False,
        window: bool = False,
        dialog_stays: bool = False,
        system_dialog: str = "",
    ) -> None:
        super().__init__()
        self.dialog = dialog
        self.dialog_stays = dialog_stays
        self.system_text = text
        self.system_window = window
        self.system_dialog = system_dialog
        self.app_looks: list[tuple] = []
        self.system_looks: list[tuple] = []
        self.taps: list[str] = []
        self.backs = 0
        self.ui_dump_calls = 0
        self.ui_xml = fixtures.BATTERY_APP_XML if dialog else fixtures.PANEL_XML

    def app_dialog_dump(
        self, title: str, button: str = "", milliseconds: int = 3000
    ) -> str:
        self.app_looks.append((title, button, milliseconds))
        return self.ui_xml if self.dialog else ""

    def ui_dump(self):
        self.ui_dump_calls += 1
        return self.ui_xml

    def ui_tap_id(self, resource_id: str) -> bool:
        self.taps.append(resource_id)
        self.dialog = self.dialog_stays
        return True

    def back(self) -> bool:
        self.backs += 1
        # The first Back closes the system request; a build that leaves the
        # app's dialog up needs the second one.
        if self.dialog_stays and self.backs == 1:
            return True
        self.dialog = False
        return True

    def system_window_has(self, text: str, milliseconds: int = 3000) -> bool:
        self.system_looks.append(("text", text, milliseconds))
        return self.system_text

    def system_dialog_package(self, milliseconds: int = 3000) -> str:
        self.system_looks.append(("dialog", milliseconds))
        return self.system_dialog

    def system_window_opened(self, milliseconds: int = 3000) -> bool:
        self.system_looks.append(("opened", milliseconds))
        return self.system_window

    def system_window_package(self) -> str:
        return "com.android.settings" if self.system_text or self.system_window else ""


class HeaderWarningTest(support.Case):
    def test_the_mark_explains_the_battery_request_first(self) -> None:
        phone = HeaderWarningPhone(text=True)
        stream = io.StringIO()
        driver = driver_for(self, phone=phone, out=stream)
        driver.step("header warning")
        step_header_warning(driver)
        self.same(
            phone.app_looks[0],
            (
                "Exempt the proxy from battery optimization",
                "Open settings",
                3000,
            ),
            "the app's explanation is read from the app-only dump and waited for",
        )
        self.same(phone.taps, ["button1"], "Open settings is the button that is pressed")
        self.same(
            phone.system_looks[0],
            ("text", "Let the proxy restart by itself", 2000),
            "the system text comes from the full dump after the button",
        )
        output = stream.getvalue()
        self.contains(
            output,
            "PASS the mark explains the battery request",
            "the app dialog settles its claim",
        )
        self.contains(
            output,
            "PASS Open settings asks the system for the exemption",
            "the system text settles the second claim",
        )
        self.same(phone.backs, 1, "one Back closes the system request")
        self.contains(
            "\n".join(phone.calls),
            "cmd deviceidle whitelist -org.phonelink.proxy.test",
            "the exemption is taken away before the tap",
        )

    def test_the_system_claim_falls_back_to_the_focus(self) -> None:
        phone = HeaderWarningPhone(window=True)
        stream = io.StringIO()
        driver = driver_for(self, phone=phone, out=stream)
        driver.step("header warning")
        step_header_warning(driver)
        self.same(
            phone.system_looks,
            [
                ("text", "Let the proxy restart by itself", 2000),
                ("dialog", 2000),
                ("opened", 2000),
            ],
            "an unstable string falls back to the system dialog, then the focus",
        )
        self.contains(
            stream.getvalue(),
            "PASS Open settings asks the system for the exemption",
            "the system window settles the claim",
        )
        self.same(
            phone.ui_dump_calls,
            0,
            "a failed system dump never falls back to the app-only dumper",
        )

    def test_android16s_prompt_settles_the_claim_without_its_wording(self) -> None:
        # ui-00035.xml of the 20261129T113640Z run: Android 16 says "Let app
        # always run in background?", owned by Settings, and mCurrentFocus
        # names no activity for a dialog window.
        phone = HeaderWarningPhone(system_dialog="com.android.settings")
        stream = io.StringIO()
        driver = driver_for(self, phone=phone, out=stream)
        driver.step("header warning")
        step_header_warning(driver)
        self.contains(
            stream.getvalue(),
            "PASS Open settings asks the system for the exemption",
            "a platform dialog from a system package settles the claim",
        )
        self.same(
            phone.system_looks,
            [
                ("text", "Let the proxy restart by itself", 2000),
                ("dialog", 2000),
            ],
            "the dump names the owner, so the focus is never asked",
        )

    def test_the_apps_own_dialog_does_not_settle_the_system_claim(self) -> None:
        phone = HeaderWarningPhone()
        stream = io.StringIO()
        driver = driver_for(self, phone=phone, out=stream)
        driver.step("header warning")
        step_header_warning(driver)
        self.contains(
            stream.getvalue(),
            "FAIL Open settings asks the system for the exemption",
            "the app's own dialog is not the system's answer",
        )

    def test_a_missing_app_dialog_fails_with_the_panel_dump(self) -> None:
        phone = HeaderWarningPhone(dialog=False)
        stream = io.StringIO()
        driver = driver_for(self, phone=phone, out=stream)
        driver.step("header warning")
        step_header_warning(driver)
        output = stream.getvalue()
        self.contains(
            output,
            "FAIL the mark explains the battery request",
            "the missing explanation is named",
        )
        self.contains(
            output,
            '  expected: the app dialog "Exempt the proxy from battery optimization" '
            'or its "Open settings" button',
            "the expected line names the dialog it looked for",
        )
        self.contains(
            output,
            '  actual: "Proxies", "New proxy"',
            "the actual line shows the panel that was on screen",
        )
        self.same(phone.taps, [], "Open settings is not pressed without the dialog")
        self.same(
            phone.system_looks,
            [],
            "no system claim is made when the dialog never appeared",
        )

    def test_a_build_that_leaves_the_dialog_up_gets_a_second_back(self) -> None:
        phone = HeaderWarningPhone(text=True, dialog_stays=True)
        stream = io.StringIO()
        driver = driver_for(self, phone=phone, out=stream)
        driver.step("header warning")
        step_header_warning(driver)
        self.same(
            phone.backs,
            2,
            "one Back for the system request and one for the app's dialog",
        )


class SettingsTest(support.Case):
    def settings(self, driver: Driver) -> dict[str, str]:
        rows = list(csv.reader(self.text(driver.paths.run_settings).splitlines()))
        return {row[0]: row[1] for row in rows[1:]}

    def test_a_full_run_writes_its_settings(self) -> None:
        driver = driver_for(self)
        driver.ssid = "PhoneLink"
        driver.address = "192.168.77.232"
        driver.app_version = "0.17.0"
        driver.passed = 2
        driver.failed = 1
        driver.finished = True
        driver.write_run_settings()
        values = self.settings(driver)
        self.same(values["kind"], "full", "a full run says so")
        self.same(values["status"], "failed", "and ends on its checks")
        self.same(values["passed"], "2", "the pass count is a row")
        self.same(values["failed"], "1", "and so is the failure count")
        self.same(values["device"], "SERIAL", "the phone is named")
        self.same(values["ssid"], "PhoneLink", "the Wi-Fi link is named")
        self.same(values["port"], "18080", "the port is named")
        self.same(values["app_build"], "0.17.0", "the build on the phone is named")
        self.same(values["capture"], "1", "the recording setting is named")
        self.same("seconds" in values, True, "a finished run has a duration")

    def test_a_filtered_run_is_never_a_full_one(self) -> None:
        driver = driver_for(self, only="stop")
        driver.finished = True
        driver.write_run_settings()
        values = self.settings(driver)
        self.same(values["kind"], "filtered", "a filtered run says so")
        self.same(values["status"], "partial", "and never claims a green full run")
        self.same(values["steps_asked"], "stop", "it says what it asked for")
        self.same("passed" in values, False, "a partial run has no pass total")
        self.same("failed" in values, False, "and no failure total")
        self.same(
            driver.paths.timings.name,
            "timings-partial.csv",
            "and keeps its own history",
        )


class PlanTest(support.Case):
    def test_a_filtered_plan_borrows_the_full_medians(self) -> None:
        full = self.sandbox.write(
            "result-live/timings.csv",
            "run,step,seconds,passed,failed,status\n"
            "r1,stop,8.0,2,0,ok\n"
            "r1,TOTAL,8.0,2,0,ok\n",
        )
        partial = self.sandbox.write(
            "result-live/timings-partial.csv",
            "run,step,seconds,passed,failed,status\n",
        )
        paths = Paths.from_env(
            {
                "PHONE_LIVE_TIMINGS": str(full),
                "PHONE_LIVE_TIMINGS_PARTIAL": str(partial),
            },
            self.sandbox.root,
            "20261128T120000Z",
            "stop",
        )
        order, estimate, plan = build_plan(paths, "stop", {"PHONE_LIVE_ETA_RUNS": "5"})
        self.same(
            order,
            ["unlock", "install", "preamble", "stop"],
            "the plan prices the preamble and the step asked for",
        )
        self.same(estimate["stop"], 8000, "the full median seeds it")
        self.contains(plan.lines[0], "~8.0s stop", "the seed is marked as borrowed")
        self.contains(plan.lines[0], "plan ", "and the plan line is the shell's")


def list_dump(*names: str, back: bool = False) -> str:
    """A panel dump whose list shows one ``card_name`` per name."""
    cards = "".join(
        f'<node text="{name}" '
        'resource-id="org.phonelink.proxy:id/card_name" />'
        for name in names
    )
    if back:
        cards += '<node resource-id="org.phonelink.proxy:id/back" />'
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<hierarchy rotation="0">'
        '<node text="Proxies" '
        'resource-id="org.phonelink.proxy:id/header_title" />'
        + cards
        + "</hierarchy>"
    )


def saved_dump(*names: str) -> str:
    """A service dump with the ``saved`` block the running service prints."""
    lines = [
        "ACTIVITY MANAGER SERVICES (dumpsys activity services)",
        "  ServiceRecord{u0 org.phonelink.proxy.test/org.phonelink.proxy.ProxyService}",
        "    Service dump:",
    ]
    if names:
        for name in names:
            lines.append(f'    |  saved       "{name}" — port 1080')
    else:
        lines.append("    |  saved       none")
    return "\n".join(lines) + "\n"


class SavedProfilesTest(support.Case):
    def test_a_stopped_service_reads_the_lists_cards(self) -> None:
        phone = FakePhone()
        phone.shell_answers.append(
            (
                "dumpsys activity service",
                "ACTIVITY MANAGER SERVICES (dumpsys activity services)\n",
            )
        )
        phone.ui_xml = list_dump("harness-one", "harness-two")
        driver = driver_for(self, phone=phone)
        self.same(
            driver.saved_profiles(),
            ["harness-one", "harness-two"],
            "a stopped service still names the profiles the list shows",
        )

    def test_a_running_service_answers_from_its_dump_first(self) -> None:
        phone = FakePhone()
        phone.shell_answers.append(
            ("dumpsys activity service", saved_dump("harness-one", "harness-two"))
        )
        phone.ui_xml = list_dump("only-the-cards-on-screen")
        driver = driver_for(self, phone=phone)
        self.same(
            driver.saved_profiles(),
            ["harness-one", "harness-two"],
            "the service's own saved block is the fast path",
        )
        self.same(
            any(call.startswith("cat ") for call in phone.calls),
            False,
            "the fast path does not read the store",
        )

    def test_the_store_index_names_every_profile_off_screen(self) -> None:
        encoded = base64.urlsafe_b64encode(b"harness-1").decode("ascii")
        phone = FakePhone()
        phone.shell_answers.append(
            (
                "state.txt",
                "saved_index_version 1\n"
                "saved_index_count 1\n"
                f"saved_index {encoded} 1080 ~ 0 0 ~ 0\n",
            )
        )
        driver = driver_for(self, phone=phone)
        self.same(
            driver.saved_profiles(),
            ["harness-1"],
            "the non-secret index answers for cards the dump cannot show",
        )

    def test_a_missing_profile_still_fails(self) -> None:
        class NewProxyPhone(FakePhone):
            def panel_tap(self, resource_id: str) -> bool:
                return True

            def sequence(self, script: str) -> bool:
                return True

            def panel_home(self) -> bool:
                return True

        phone = NewProxyPhone()
        phone.ui_xml = list_dump("harness-other", back=True)
        stream = io.StringIO()
        driver = driver_for(self, phone=phone, out=stream)
        driver.step("new proxy")
        step_new_proxy(driver)
        output = stream.getvalue()
        self.contains(
            output,
            "FAIL New proxy is saved under its name",
            "a profile absent from the store and the list still fails",
        )
        self.contains(
            output,
            'expected: a saved profile named "harness-new"',
            "the failure says what it wanted",
        )
        self.contains(
            output,
            'actual: saved profiles: "harness-other"',
            "and what the list actually showed",
        )


DAILY_DUMP = """\
ACTIVITY MANAGER SERVICES (dumpsys activity services)
  ServiceRecord{7c1d8e5 u0 org.phonelink.proxy/.ProxyService}
    packageName=org.phonelink.proxy
    processName=org.phonelink.proxy
    app=ProcessRecord{5f3a2b1 4321:org.phonelink.proxy/u0a319}
    createTime=-5m30s123ms lastActivity=-5m30s123ms
    executingStart=-5m30s123ms restartTime=-5m30s123ms
    startRequested=true delayedStop=false stopIfKilled=false callStart=false
    lastStartId=1
    Service dump:
    |  Phone link proxy — a SOCKS5 listener
    |  Right now
    |  contract_version 1
    |  action org.phonelink.proxy.action.START gate=foreground
    |  state       "PhoneLink" listening on 0.0.0.0:1081 · 28 clients
    |  profile     "PhoneLink"
    |  running     "PhoneLink" · port 1081 · ↓ 218.8 MB · ↑ 1.2 GB · 28 clients
    |  traffic     ↓ 218.8 MB · ↑ 1.2 GB in this run
    |  using       port 1081 · SSID PhoneLink · user proxy
    |  max_connections 256
    |  udp         UDP ASSOCIATE supported; BIND refused
    |  egress      none: waiting for a cellular network, retrying in 8s
    |  auto-start  true
    |  oem_autostart unreadable (DokeOS list is signature-protected)
    |  last_boot   no_broadcast 1730000000000
    |  adb_wifi    off (Android's switch is off)
    |  wifi_lock   held · setting on
    |  tile        PhoneLink
    |  tile_start  start
    |  tile_stop   stop
    |  tile_cycle  both
    |  saved       "PhoneLink" — port 1081 · SSID PhoneLink · user proxy · auto-start on · wireless debugging off
"""

# The same instance after traffic crossed it: only the values a live proxy
# updates by itself, plus the ActivityManager's uptime stamps.
DAILY_DUMP_WITH_COUNTERS = (
    DAILY_DUMP.replace("· 28 clients", "· 24 clients")
    .replace("↓ 218.8 MB", "↓ 219.1 MB")
    .replace("↑ 1.2 GB", "↑ 1.3 GB")
    .replace("createTime=-5m30s123ms lastActivity=-5m30s123ms",
             "createTime=-5m30s123ms lastActivity=-1m2s345ms")
    .replace("executingStart=-5m30s123ms restartTime=-5m30s123ms",
             "executingStart=-5m30s123ms restartTime=-1m2s345ms")
    .replace("no_broadcast 1730000000000", "no_broadcast 1730000042000")
    .replace("retrying in 8s", "retrying now")
)


class DailyDumpTest(support.Case):
    def cleanup_driver(self, before: str, after: str, stream: io.StringIO) -> Driver:
        phone = FakePhone()
        phone.clock_summary = "screenstream recording_from_ns 1000000000, 0 ppm"
        phone.recording_seconds = 10.0
        phone.shell_answers.append(
            ("dumpsys activity service org.phonelink.proxy/", after)
        )
        driver = driver_for(self, phone=phone, out=stream)
        driver.stable_before = before
        driver.finished = True
        return driver

    def test_live_counters_do_not_make_the_daily_proxy_touched(self) -> None:
        stream = io.StringIO()
        driver = self.cleanup_driver(DAILY_DUMP, DAILY_DUMP_WITH_COUNTERS, stream)
        self.same(driver.cleanup(), 0, "counters moving is a green cleanup")
        output = stream.getvalue()
        self.contains(
            output,
            "PASS the daily proxy is untouched",
            "the proxy is still untouched when only its counters moved",
        )
        self.same(
            "FAIL the daily proxy is untouched" in output,
            False,
            "a live counter is never a failure",
        )

    def test_a_structural_change_still_fails(self) -> None:
        changes = [
            (
                "a profile removed",
                DAILY_DUMP.replace(
                    '    |  saved       "PhoneLink" — port 1081 · SSID PhoneLink · '
                    "user proxy · auto-start on · wireless debugging off\n",
                    "",
                ),
                'saved       "PhoneLink"',
            ),
            (
                "a port changed",
                DAILY_DUMP.replace("1081", "1082"),
                "0.0.0.0:1082",
            ),
            (
                "a listener address changed",
                DAILY_DUMP.replace("0.0.0.0:1081", "192.168.77.1:1081"),
                "192.168.77.1:1081",
            ),
        ]
        for label, after, changed in changes:
            with self.subTest(label):
                stream = io.StringIO()
                driver = self.cleanup_driver(DAILY_DUMP, after, stream)
                self.same(driver.cleanup(), 1, label + " fails the run")
                output = stream.getvalue()
                self.contains(
                    output,
                    "FAIL the daily proxy is untouched",
                    label + " is a failure",
                )
                self.contains(output, "  expected: true", label + " keeps the expected value")
                self.contains(
                    output,
                    "  actual: the normalized dump differs",
                    label + " says the normalized dump differs",
                )
                self.contains(
                    output,
                    changed,
                    label + " is shown in the normalized difference",
                )


class CleanupTest(support.Case):
    def cleanup_driver(self, phone: FakePhone, stream: io.StringIO, **env) -> Driver:
        driver = driver_for(self, phone=phone, out=stream, env=env)
        driver.finished = True
        return driver

    def test_cleanup_puts_the_phone_back_and_finishes_the_evidence(self) -> None:
        phone = FakePhone()
        phone.clock_summary = "screenstream recording_from_ns 1000000000, 0 ppm"
        phone.recording_seconds = 10.0
        phone.shell_answers.append(("dumpsys activity service org.phonelink.proxy/", "same"))
        stream = io.StringIO()
        driver = self.cleanup_driver(phone, stream)
        driver.stable_before = "same"
        code = driver.cleanup()
        output = stream.getvalue()
        self.same(code, 0, "a green cleanup exits green")
        self.contains(output, "PASS the run leaves no screen dumps", "the dumps are gone")
        self.contains(output, "PASS the daily proxy is untouched", "the daily proxy is read back")
        self.contains(
            output,
            "PASS the recording and the phone share a clock "
            "(screenstream recording_from_ns 1000000000, 0 ppm)",
            "the exact clock is a claim",
        )
        self.contains(
            output,
            "PASS the recording plays from its first byte (10.000 s)",
            "the fast-start recording is a claim",
        )
        self.contains(output, "4 passed, 0 failed", "the cleanup claims are the run's")
        timings = list(csv.reader(self.text(driver.paths.timings).splitlines()))
        self.same(
            timings[1][1:],
            ["TOTAL", "0.0", "4", "0", "ok"],
            "a full run ends with a TOTAL row",
        )
        self.same(driver.paths.run_settings.is_file(), True, "run.csv is written")

    def test_a_screenstream_pull_failure_fails_the_run(self) -> None:
        phone = FakePhone()
        phone.screenstream_failed = (
            "the screenstream recording did not pull: exit 1"
        )
        phone.shell_answers.append(("dumpsys activity service org.phonelink.proxy/", "same"))
        stream = io.StringIO()
        driver = self.cleanup_driver(phone, stream)
        driver.stable_before = "same"
        code = driver.cleanup()
        output = stream.getvalue()
        self.same(code, 1, "a recording that did not pull fails the run")
        self.contains(
            output,
            "FAIL the screenstream recording is finalised",
            "the claim says which half failed",
        )
        self.contains(
            output,
            "the screenstream recording did not pull",
            "and the provider's answer is the reason",
        )

    def test_a_missing_clock_is_not_a_bare_fail(self) -> None:
        phone = FakePhone()
        phone.clock_failed = True
        phone.clock_error = (
            "screenstream's final recording reply had no recording_from_ns"
        )
        phone.shell_answers.append(("dumpsys activity service org.phonelink.proxy/", "same"))
        stream = io.StringIO()
        driver = self.cleanup_driver(phone, stream)
        driver.stable_before = "same"
        code = driver.cleanup()
        output = stream.getvalue()
        self.same(code, 1, "a missing clock fails the run")
        self.contains(output, "FAIL the recording and the phone share a clock", "the claim")
        self.contains(
            output,
            "  expected: screenstream's recording_from_ns",
            "the expected value",
        )
        self.contains(
            output,
            "  actual: screenstream's final recording reply had no "
            "recording_from_ns",
            "and what the clock said",
        )

    def test_a_filtered_run_writes_PARTIAL_not_TOTAL(self) -> None:
        phone = FakePhone()
        phone.recording_seconds = 10.0
        stream = io.StringIO()
        driver = driver_for(self, only="stop", phone=phone, out=stream)
        driver.finished = True
        driver.cleanup()
        rows = list(csv.reader(self.text(driver.paths.timings).splitlines()))
        self.same(rows[1][1], "PARTIAL", "a filtered run never writes TOTAL")
        self.same(rows[1][-1], "partial", "and says it was partial")
        self.contains(
            stream.getvalue(),
            "partial run: 0 of 25 steps (stop); no TOTAL row in timings-partial.csv",
            "the log says what it was",
        )


class PicturesBudgetTest(support.Case):
    def pictures_driver(
        self, body: str, budget: str, stream: io.StringIO
    ) -> Driver:
        script = self.sandbox.install_script("pictures.py", body)
        return driver_for(
            self,
            out=stream,
            env={
                "PHONE_LIVE_PICTURES": str(script),
                "PHONE_LIVE_PICTURES_BUDGET": budget,
            },
        )

    def test_under_the_budget_passes_with_the_cost_and_the_budget(self) -> None:
        stream = io.StringIO()
        driver = self.pictures_driver(
            "#!/usr/bin/env python3\nprint('frame-1-check.png')\n",
            "90",
            stream,
        )
        driver._pictures()
        output = stream.getvalue()
        self.same(driver.failed, 0, "nothing failed")
        self.matches(
            output,
            r"PASS the failed checks bring their own pictures "
            r"\(1 frames, [0-9.]+ s\)",
            "the pictures check says how many and how long",
        )
        self.matches(
            output,
            r"PASS the pictures fit the post-processing budget "
            r"\([0-9.]+ s of 90 s\)",
            "the budget check says the cost and the budget",
        )

    def test_over_the_budget_fails_with_the_seconds(self) -> None:
        stream = io.StringIO()
        driver = self.pictures_driver(
            "#!/usr/bin/env python3\nimport time\ntime.sleep(0.05)\n"
            "print('frame-1-check.png')\n",
            "0.001",
            stream,
        )
        driver._pictures()
        output = stream.getvalue()
        self.same(driver.failed, 1, "the budget check fails the run")
        self.contains(
            output,
            "FAIL the pictures fit the post-processing budget",
            "the claim",
        )
        self.contains(
            output,
            "  expected: at most 0.001 s in pictures.py",
            "the budget",
        )
        self.matches(
            output,
            r"  actual: [0-9.]+ s in pictures\.py",
            "the seconds it took",
        )


if __name__ == "__main__":
    unittest.main()
