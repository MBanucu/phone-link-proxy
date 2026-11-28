"""The run's own logic: verdict rows, timings, settings, plan and cleanup.

Everything here drives a ``FakePhone``: no adb, no uiautomator, no recording.
The claims are the real ones from ``live.steps``, so a broken claim is proven
to print the expected and actual values rather than a bare ``FAIL``.
"""

from __future__ import annotations

import csv
import io
import unittest

from ..live_harness_tests import support
from harness import evidence
from live.runner import Driver, Paths, build_plan
from live.steps import step_stop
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


class CleanupTest(support.Case):
    def cleanup_driver(self, phone: FakePhone, stream: io.StringIO, **env) -> Driver:
        driver = driver_for(self, phone=phone, out=stream, env=env)
        driver.finished = True
        return driver

    def test_cleanup_puts_the_phone_back_and_finishes_the_evidence(self) -> None:
        phone = FakePhone()
        phone.clock_summary = "16 edges, +/- 4.5 ms, 308 s"
        phone.clock_fit = "4.5"
        phone.remuxed = True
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
            "PASS the recording and the phone share a clock (16 edges, +/- 4.5 ms, 308 s)",
            "the clock fit is a claim",
        )
        self.contains(output, "PASS the recording plays from its first byte", "the remux is a claim")
        self.contains(output, "4 passed, 0 failed", "the cleanup claims are the run's")
        timings = list(csv.reader(self.text(driver.paths.timings).splitlines()))
        self.same(
            timings[1][1:],
            ["TOTAL", "0.0", "4", "0", "ok"],
            "a full run ends with a TOTAL row",
        )
        self.same(driver.paths.run_settings.is_file(), True, "run.csv is written")

    def test_a_bad_clock_fit_is_not_a_bare_fail(self) -> None:
        phone = FakePhone()
        phone.clock_summary = "16 edges, +/- 20.0 ms, 308 s"
        phone.clock_fit = "20.0"
        phone.shell_answers.append(("dumpsys activity service org.phonelink.proxy/", "same"))
        stream = io.StringIO()
        driver = self.cleanup_driver(phone, stream)
        driver.stable_before = "same"
        code = driver.cleanup()
        output = stream.getvalue()
        self.same(code, 1, "a bad fit fails the run")
        self.contains(output, "FAIL the recording and the phone share a clock", "the claim")
        self.contains(output, "  expected: a fit of at most 10 ms", "the expected value")
        self.contains(output, "  actual: 16 edges, +/- 20.0 ms, 308 s", "and what the fit was")

    def test_a_filtered_run_writes_PARTIAL_not_TOTAL(self) -> None:
        phone = FakePhone()
        phone.remuxed = True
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


if __name__ == "__main__":
    unittest.main()
