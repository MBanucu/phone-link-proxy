"""The verdicts: PASS/FAIL text, both CSV row shapes and the delegation."""

from __future__ import annotations

import csv
import io
import unittest
from unittest import mock

from ..live_harness_tests import support
from harness import evidence
from live.plan import Paths
from live.runner import Driver
from live.steps import step_stop
from live.verdicts import Verdicts
from .fake import FakePhone
from .test_runner import driver_for

RUN_ID = "20261128T120000Z"


def verdicts_for(
    case: support.Case,
    *,
    phone: FakePhone | None = None,
    out: io.StringIO | None = None,
) -> Verdicts:
    phone = phone or FakePhone()
    paths = Paths.from_env(
        {"PHONE_LIVE_ARTIFACTS": str(case.sandbox.artifacts)},
        case.sandbox.root,
        RUN_ID,
        "",
    )
    paths.artifacts.mkdir(parents=True, exist_ok=True)
    for path, header in (
        (paths.checks, evidence.CHECKS_HEADER),
        (paths.failures, evidence.FAILURES_HEADER),
    ):
        path.write_text(header + "\n", encoding="utf-8")
    return Verdicts(
        paths=paths,
        run_id=RUN_ID,
        now_ms=lambda: 1000,
        out=out or io.StringIO(),
        phone=lambda: phone,
        capture_dir="/sdcard/Android/data/org.phonelink.capture/files",
    )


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
        self.contains(row[3], "tests/python/live_driver_tests/test_verdicts.py", "the file")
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
        self.same(
            (driver.verdicts.step_pass, driver.verdicts.step_fail),
            (1, 1),
            "the step counts both",
        )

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


class DirectVerdictTest(support.Case):
    def test_checks_csv_keeps_its_eight_columns(self) -> None:
        verdicts = verdicts_for(self)
        verdicts.step_name = "panel"
        verdicts.expect("the panel opens", True, False)
        rows = list(csv.reader(self.text(verdicts.paths.checks).splitlines()))
        self.same(
            rows[0],
            ["run", "step", "verdict", "file", "line", "function", "decided_ms", "claim"],
            "the header is still the shell's eight columns",
        )
        self.same(len(rows[1]), 8, "one verdict is still eight fields")
        self.same(
            rows[1][:3],
            [RUN_ID, "panel", "fail"],
            "the run, step and verdict are the first three",
        )
        self.contains(
            rows[1][3],
            "tests/python/live_driver_tests/test_verdicts.py",
            "the file is still the deciding one",
        )
        self.same(rows[1][4].isdigit(), True, "the line is still a number")
        self.same(
            rows[1][5],
            "test_checks_csv_keeps_its_eight_columns",
            "the function is still the decider",
        )
        self.same(rows[1][6].isdigit(), True, "decided_ms is still a millisecond stamp")
        self.same(rows[1][7], "the panel opens", "the claim is still the last field")

    def test_failures_csv_keeps_its_five_columns(self) -> None:
        phone = FakePhone()
        phone.screenstream_recording = True
        verdicts = verdicts_for(self, phone=phone)
        verdicts.step_name = "tile"
        verdicts.expect("the tile is bound", True, False)
        verdicts.flush_failures("900000000")
        rows = list(csv.reader(self.text(verdicts.paths.failures).splitlines()))
        self.same(
            rows[0],
            ["check", "step", "start_ns", "fail_ns", "end_ns"],
            "the header is still the shell's five columns",
        )
        self.same(len(rows[1]), 5, "one failure is still five fields")
        self.same(
            rows[1],
            ["1", "tile", "900000000", "1000000000", "1000000000"],
            "the check, step and three phone instants are unchanged",
        )

    def test_the_failure_context_keeps_its_lines(self) -> None:
        phone = FakePhone()
        phone.screenstream_recording = True
        phone.capture_dumps = True
        phone.shell_answers.extend(
            [
                ("actions.csv", "a1,b\r\na2,c\n"),
                ("ui-index.csv", "u1\n"),
                ("events.csv", "e1\n"),
            ]
        )
        stream = io.StringIO()
        verdicts = verdicts_for(self, phone=phone, out=stream)
        verdicts.step_name = "panel"
        verdicts.pass_("the panel opens")
        verdicts.fail("the list is reachable")
        output = stream.getvalue()
        self.contains(
            output,
            "  previous check: PASS the panel opens",
            "the context names the check before the failure",
        )
        self.contains(
            output,
            "  phone clock: 1.00 s since boot (device_ns ~1000000000)",
            "the phone clock is the failure's instant",
        )
        self.contains(output, "  last actions:  a1,b|a2,c", "the last actions")
        self.contains(output, "  last captures: u1", "the last captures")
        self.contains(output, "  last events:   e1", "the last events")


class DelegationTest(support.Case):
    def test_driver_expect_and_fail_use_the_verdicts_counters(self) -> None:
        driver = driver_for(self)
        self.same(isinstance(driver.verdicts, Verdicts), True, "the driver composes one Verdicts")
        with mock.patch.object(
            driver.verdicts, "expect", wraps=driver.verdicts.expect
        ) as expect:
            self.same(driver.expect("a claim", True, True), True, "the answer comes back")
        expect.assert_called_once()
        self.same(driver.verdicts.passed, 1, "the verdicts object decided it")
        self.same(driver.passed, 1, "the driver reads that one counter")
        with mock.patch.object(
            driver.verdicts, "fail", wraps=driver.verdicts.fail
        ) as fail:
            driver.fail("another claim")
        fail.assert_called_once()
        self.same(driver.verdicts.failed, 1, "the verdicts object recorded it")
        self.same(driver.failed, 1, "the driver reads that one counter")
        driver.verdicts.passed = 7
        driver.verdicts.failed = 3
        self.same(
            (driver.passed, driver.failed),
            (7, 3),
            "the driver has no second counter of its own",
        )


if __name__ == "__main__":
    unittest.main()
