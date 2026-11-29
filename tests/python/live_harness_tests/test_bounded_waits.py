"""The bounded waits: a stable tap target and an asynchronous tunnel start.

No adb and no curl: the tap gets a scripted list of bounds, and the driver's
``through`` is a scripted answer. Both waits have a budget, and a value that
never comes still fails with the detail it printed before the wait existed.
"""

from __future__ import annotations

import io
import unittest

from . import support
from harness import phone as phone_module
from live import runner
from live.runner import Driver


class TapPhone:
    """A phone whose dumps and taps are a script, with a clock the test moves."""

    def __init__(self, points, *, frozen: bool = False) -> None:
        self.points = list(points)
        self.frozen = frozen
        self.looks = 0
        self.taps: list[tuple[int, int]] = []
        self.events: list[tuple[str, tuple[int, int] | None]] = []
        self.waits: list[int] = []
        self.settles = 0
        self.clock = 0

    def ui_bounds(self, resource_id: str) -> tuple[int, int] | None:
        point = self.points[min(self.looks, len(self.points) - 1)]
        self.looks += 1
        self.events.append(("bounds", point))
        return point

    def tap(self, x: int, y: int) -> bool:
        self.taps.append((x, y))
        self.events.append(("tap", (x, y)))
        return True

    def settle(self, quiet_ms: int = 250) -> bool:
        self.settles += 1
        return True

    def wait_change(self, milliseconds: int = 2000) -> bool:
        self.waits.append(milliseconds)
        if not self.frozen:
            self.clock += milliseconds
        return False

    def now_ms(self) -> int:
        return self.clock


class TapWaitTest(support.Case):
    def tap(self, phone: TapPhone, resource_id: str = "button1") -> bool:
        return phone_module.Phone.ui_tap_id(phone, resource_id)

    def test_a_moving_control_is_not_tapped_until_its_bounds_hold(self) -> None:
        phone = TapPhone([(10, 10), (20, 20), (20, 20)])
        self.true(self.tap(phone), "the stable dump is a tap")
        self.same(phone.taps, [(20, 20)], "the tap uses the stable point")
        self.same(
            phone.events,
            [
                ("bounds", (10, 10)),
                ("bounds", (20, 20)),
                ("bounds", (20, 20)),
                ("tap", (20, 20)),
            ],
            "nothing is tapped while the bounds are still moving",
        )
        self.same(phone.settles, 1, "the tap settles once")

    def test_a_control_that_appears_after_two_dumps_is_tapped(self) -> None:
        phone = TapPhone([None, None, (7, 9), (7, 9)])
        self.true(self.tap(phone), "the control appeared and held still")
        self.same(phone.taps, [(7, 9)], "one tap, at the point it settled")
        self.same(phone.looks, 4, "two empty dumps, then the stable pair")

    def test_bounds_that_never_hold_still_are_never_tapped(self) -> None:
        phone = TapPhone([(point, point) for point in range(20)])
        self.false(self.tap(phone), "a moving control is not a tap")
        self.same(phone.taps, [], "no tap was issued")
        self.same(
            sum(phone.waits) <= phone_module.UI_TAP_BUDGET_MS,
            True,
            "the wait stops inside its budget",
        )
        self.same(phone.settles, 0, "nothing settled because nothing was tapped")

    def test_a_control_that_never_appears_is_false_after_the_budget(self) -> None:
        phone = TapPhone([None])
        self.false(self.tap(phone), "a missing control is still not found")
        self.same(phone.taps, [], "a missing control is never tapped")
        self.same(phone.looks, 7, "the 3 s budget ends the dumps")
        self.same(phone.waits, [500] * 6, "the dumps are 500 ms apart")
        self.same(sum(phone.waits), 3000, "the whole wait is the budget")

    def test_a_stopped_clock_is_still_bounded_by_the_dump_cap(self) -> None:
        phone = TapPhone([None], frozen=True)
        self.false(self.tap(phone), "a frozen clock still returns")
        self.same(
            phone.looks,
            phone_module.UI_TAP_MAX_DUMPS,
            "the dump cap is the second bound",
        )


def driver_for(case: support.Case, answers: list[bool], stream: io.StringIO):
    """A driver with a scripted ``through``, no phone and no adb."""
    sleeps: list[float] = []
    diagonal: list[int] = []
    driver = Driver(
        env={
            "PHONE_LIVE_ETA": "0",
            "PHONE_LIVE_ARTIFACTS": str(case.sandbox.artifacts),
        },
        root=case.sandbox.root,
        run_id="20261129T120000Z",
        artifacts=case.sandbox.artifacts,
        phone=None,
        serial="SERIAL",
        out=stream,
        now_ms=lambda: 1000,
        sleep=sleeps.append,
    )
    driver.open_evidence()
    calls: list[tuple[int, str, str]] = []

    def through(port: int, user: str, password: str) -> bool:
        calls.append((port, user, password))
        return answers[min(len(calls) - 1, len(answers) - 1)]

    driver.through = through
    driver.uplink_diag = lambda port: diagonal.append(port)
    return driver, calls, sleeps, diagonal


class TunnelWaitTest(support.Case):
    def test_a_slow_start_that_becomes_a_200_passes(self) -> None:
        stream = io.StringIO()
        driver, calls, sleeps, diagonal = driver_for(
            self, [False, False, False, True], stream
        )
        driver.step("card toggle")
        driver.tunnel_check("and requests go through it")
        output = stream.getvalue()
        self.contains(
            output,
            "PASS and requests go through it",
            "the 200 after a slow start is a pass",
        )
        self.same(len(calls), 4, "the first three looks were too early")
        self.same(sleeps, [1.0, 1.0, 1.0], "the polls are one second apart")
        self.same(diagonal, [], "a pass asks the uplink nothing")

    def test_an_immediate_200_polls_once(self) -> None:
        stream = io.StringIO()
        driver, calls, sleeps, diagonal = driver_for(self, [True], stream)
        driver.step("card toggle")
        driver.tunnel_check("and requests go through it")
        self.contains(
            stream.getvalue(),
            "PASS and requests go through it",
            "the first look is enough",
        )
        self.same(len(calls), 1, "no second curl after a 200")
        self.same(sleeps, [], "and no sleep")
        self.same(diagonal, [], "and no uplink diagnosis")

    def test_a_tunnel_that_never_answers_fails_with_the_old_detail(self) -> None:
        stream = io.StringIO()
        driver, calls, sleeps, diagonal = driver_for(self, [False], stream)
        driver.step("card toggle")
        driver.tunnel_check("and requests go through it")
        output = stream.getvalue()
        attempts = max(
            1, int(runner.TUNNEL_BUDGET_MS / runner.TUNNEL_POLL_MS)
        )
        self.contains(
            output,
            "FAIL and requests go through it",
            "the claim is still named",
        )
        self.contains(
            output,
            "  expected: a 200 through the tunnel",
            "the expected line is unchanged",
        )
        self.contains(
            output,
            "  actual: curl did not get a 200",
            "the actual line is unchanged",
        )
        self.same(len(calls), attempts, "the retry is bounded by the budget")
        self.same(
            sleeps,
            [runner.TUNNEL_POLL_MS / 1000.0] * (attempts - 1),
            "the polls are one second apart and stop at the budget",
        )
        self.same(diagonal, [18080], "the failure still asks uplink_diag")

    def test_the_failure_text_does_not_hide_the_wait(self) -> None:
        # The failure is the same claim and detail as before the poll; the
        # evidence for the wait is the call count, not a rewritten message.
        stream = io.StringIO()
        driver, calls, _, _ = driver_for(self, [False], stream)
        driver.step("card toggle")
        driver.tunnel_check("and requests go through it")
        self.same(
            stream.getvalue().count("\nPASS "),
            0,
            "a never-200 is never a pass",
        )
        self.same(len(calls) > 1, True, "it was looked at more than once")


if __name__ == "__main__":
    unittest.main()
