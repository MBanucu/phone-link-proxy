"""The run's claims and the evidence a failure leaves.

A passing claim prints ``PASS`` and appends one ``checks.csv`` row; a failing
one prints ``FAIL`` with expected/actual, appends the row, remembers the phone's
instant and prints the failure context (previous check, phone clock, last
actions, captures and events). The step's failures become ``failures.csv`` rows
when it ends. It asks a phone getter for the phone; it knows no run loop.
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterable, TextIO

from harness import evidence

if TYPE_CHECKING:
    from .runner import Paths


def _show(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "nothing"
    return str(value)


class Verdicts:
    """The run's claims, their rows, and the evidence a failure leaves."""

    def __init__(
        self, *, paths: "Paths", run_id: str, now_ms: Callable[[], int],
        out: TextIO, phone: Callable[[], object | None], capture_dir: str,
    ) -> None:
        self.paths = paths
        self.run_id = run_id
        self.now_ms = now_ms
        self.out = out
        self._phone = phone
        self.capture_dir = capture_dir
        self.passed = 0
        self.failed = 0
        self.step_name = ""
        self.step_pass = 0
        self.step_fail = 0
        self.last_check = ""
        self.failure_ns: str = ""
        self.failure_count = 0
        self.step_failure_rows: list[tuple[int, str]] = []

    def _caller(self):
        return inspect.currentframe().f_back.f_back

    def _relative(self, filename: str) -> str:
        try:
            return str(Path(filename).resolve().relative_to(self.paths.root.resolve()))
        except (ValueError, OSError):
            return filename.lstrip("./")

    def _checks_row(self, verdict: str, claim: str, frame) -> None:
        evidence.append_check(
            self.paths.checks, run=self.run_id, step=self.step_name,
            verdict=verdict, file=self._relative(frame.f_code.co_filename),
            line=frame.f_lineno, function=frame.f_code.co_name,
            decided_ms=self.now_ms(), claim=claim,
        )

    def _verdict(
        self, claim: str, passed: bool, *, note: str = "",
        expected: str | None = None, actual: str | None = None, frame,
    ) -> None:
        printed = claim + (f" {note}" if note and passed else "")
        if passed:
            self.passed += 1
            self.step_pass += 1
            print(f"PASS {printed}", file=self.out)
            self._checks_row("pass", printed, frame)
            self.last_check = f"PASS {printed}"
            return
        self.failed += 1
        self.step_fail += 1
        print(f"FAIL {claim}", file=self.out)
        if expected is not None:
            print(f"  expected: {expected}", file=self.out)
        if actual is not None:
            print(f"  actual: {actual}", file=self.out)
        self._checks_row("fail", claim, frame)
        self.record_failure()
        self.failure_context()
        self.last_check = f"FAIL {claim}"

    def expect(
        self, claim: str, expected, actual, note: str = "", *,
        expected_detail: str | None = None,
        actual_detail: str | None = None, frame=None,
    ) -> bool:
        frame = frame or self._caller()
        passed = actual == expected
        self._verdict(
            claim, passed, note=note,
            expected=(expected_detail if expected_detail is not None
                      else _show(expected)),
            actual=(actual_detail if actual_detail is not None else _show(actual)),
            frame=frame,
        )
        return passed

    def contains(
        self, claim: str, needle, haystack: str, note: str = "", *,
        expected_detail: str | None = None, frame=None,
    ) -> bool:
        frame = frame or self._caller()
        if hasattr(needle, "search"):
            passed = needle.search(haystack or "") is not None
            wanted = expected_detail or f"a match for {needle.pattern!r}"
        else:
            passed = needle in (haystack or "")
            wanted = expected_detail or f"{needle!r} in the answer"
        self._verdict(
            claim, passed, note=note, expected=wanted,
            actual=(haystack or "")[-400:], frame=frame,
        )
        return passed

    def prefix(
        self, claim: str, actual: str | None, prefixes: Iterable[str],
        note: str = "", *, frame=None,
    ) -> bool:
        frame = frame or self._caller()
        options = tuple(prefixes)
        passed = actual is not None and any(
            actual.startswith(option) for option in options
        )
        self._verdict(
            claim, passed, note=note,
            expected="one of " + ", ".join(repr(option) for option in options),
            actual=_show(actual), frame=frame,
        )
        return passed

    def pass_(self, claim: str, note: str = "", *, frame=None) -> None:
        self._verdict(claim, True, note=note, frame=frame or self._caller())

    def fail(
        self, claim: str, expected: str | None = None,
        actual: str | None = None, *, frame=None,
    ) -> None:
        # A failure always says what was wanted and what happened, even when the
        # caller only knows that a control was not reachable.
        self._verdict(
            claim, False,
            expected=expected if expected is not None else "the claim to hold",
            actual=actual if actual is not None else "it did not",
            frame=frame or self._caller(),
        )

    def regex(self, pattern: str, text: str) -> bool:
        return re.search(pattern, text or "", re.MULTILINE) is not None

    def record_failure(self) -> None:
        """Remember where in the recording this failed check was decided."""
        phone = self._phone()
        if phone is None or not getattr(phone, "screenstream_recording", False):
            return
        if not self.step_name:
            return
        ns = phone.device_ns()
        if ns is None:
            return
        self.failure_ns = str(ns)
        self.failure_count += 1
        self.step_failure_rows.append((self.failure_count, str(ns)))

    def failure_context(self) -> None:
        phone = self._phone()
        if phone is None or not getattr(phone, "capture_dumps", False):
            return
        if self.failure_ns:
            clock = format(int(self.failure_ns) / 1e9, ".2f")
        else:
            clock = phone.shell("cut", "-d' '", "-f1", "/proc/uptime")
        actions = "|".join(
            phone.shell("tail", "-n", "3", f"{self.capture_dir}/actions.csv")
            .replace("\r", "").splitlines()
        )
        captures = "|".join(
            phone.shell("tail", "-n", "2", f"{self.capture_dir}/ui-index.csv")
            .replace("\r", "").splitlines()
        )
        events = "|".join(
            phone.shell("tail", "-n", "2", f"{self.capture_dir}/events.csv")
            .replace("\r", "").splitlines()
        )
        if self.last_check:
            print(f"  previous check: {self.last_check}", file=self.out)
        if clock:
            try:
                nanos = int(float(clock) * 1_000_000_000)
            except ValueError:
                nanos = 0
            print(
                f"  phone clock: {clock} s since boot (device_ns ~{nanos})",
                file=self.out,
            )
        if actions:
            print(f"  last actions:  {actions}", file=self.out)
        if captures:
            print(f"  last captures: {captures}", file=self.out)
        if events:
            print(f"  last events:   {events}", file=self.out)

    def flush_failures(self, step_start_ns: str) -> None:
        """Write the ended step's failure rows, using the phone's clock."""
        if not self.step_failure_rows:
            return
        end_ns = "0"
        phone = self._phone()
        if phone is not None:
            ns = phone.device_ns()
            if ns is not None:
                end_ns = str(ns)
        for check, fail_ns in self.step_failure_rows:
            evidence.append_failure(
                self.paths.failures, check, self.step_name,
                int(step_start_ns or 0), int(fail_ns), int(end_ns),
            )
        self.step_failure_rows = []
