"""The live run: verdicts, evidence, ETA, the phone edge and the cleanup.

This is the Python replacement for ``tests/live/proxy-app.sh``. The steps live
in :mod:`live.steps`; this module is everything around them, and it keeps the
shell's contract:

* every verdict prints ``PASS``/``FAIL`` and appends one row to ``checks.csv``
  with the file and line that asked;
* every step appends one row to ``timings.csv`` (or ``timings-partial.csv``), and
  the run appends ``TOTAL`` or ``PARTIAL`` — never rewriting history;
* a failed tunnel check asks the phone whose fault it was, prints the answer
  under the ``FAIL`` and writes ``uplink.csv``;
* the estimate is ``harness.eta`` over the same history, with the same plan,
  mark and ticker lines;
* cleanup stops the capture, puts back the settings, removes every test
  profile, compares the daily proxy's dump, maps the recording's clock and
  decides the clock, recording and picture claims.

The phone itself is :class:`harness.phone.Phone`; this module makes the claims
and decides the verdicts. A test can pass its own phone object: the driver only
calls the methods on it.
"""

from __future__ import annotations

import base64
import difflib
import inspect
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Sequence, TextIO

from harness import clock, eta, evidence
from harness.phone import Phone

from .steps import STEPS, Step, preamble

ROOT = Path(__file__).resolve().parents[3]

START = "org.phonelink.proxy.action.START"
STOP = "org.phonelink.proxy.action.STOP"
USER_NAME = "phonelink-test"
PASSWORD = "phonelink-test-password"
CLASS = "org.phonelink.proxy"

# A card press starts its listener asynchronously: the app logs the start and
# binds the port a moment later. One curl at that instant says "no 200" about a
# working app, so the tunnel check polls. The cap keeps a broken listener a
# bounded failure rather than a retry that never ends.
TUNNEL_BUDGET_MS = 20000
TUNNEL_POLL_MS = 1000

# Every name the harness has ever saved. Cleanup deletes only the ones the phone
# still names, because deleting a name that is not there puts an error in the
# shade once per name.
HARNESS_PROFILES = (
    "harness-panel",
    "harness-save",
    "harness-one",
    "harness-new",
    "harness-saveas",
    "harness-saveas-new",
    "harness-events-a",
    "harness-events-b",
    "inside-a",
    "inside-b",
    "gone-a",
    "gone-b",
    "harness-tile-a",
    "harness-tile-b",
    "harness-tile-c",
)

# The daily proxy's dump is live: it carries the counters the proxy updates
# while it serves. The laptop's own uplink is that proxy, so the harness's
# traffic moves them even when nothing about the configuration changed. These
# are the only fields the before/after comparison ignores; a listener's address
# and port, the package and service identity, the profiles, the actions and the
# saved configuration stay in the comparison.
_COUNTER_LINE = re.compile(r"^\s*(?:\|\s*)?(?:state|running|traffic)\b")
_CLIENTS = re.compile(r"(?P<key>· )\d+ clients?")
_BYTES = re.compile(r"(?P<key>[↓↑]) \d+(?:\.\d+)? (?:B|kB|MB|GB)")
_RETRY = re.compile(r"\bretrying (?:now|in \d+s)\b")
_EPOCH = re.compile(r"(?P<key>\blast_boot\s+no_broadcast\s+)\d+")
_TIMESTAMP = re.compile(
    r"(?P<key>\b(?:createTime|lastActivity|executingStart|restartTime|"
    r"lastUpdateTime|activeSince)=)\S+"
)


def normalized_dump(dump: str) -> str:
    """A dump with the values that move by themselves replaced by placeholders.

    The service prints its client count and its ↓/↑ byte counters in ``state``,
    ``running`` and ``traffic``; the ActivityManager header around it prints
    uptime stamps. None of those are configuration, and the laptop's own
    connection through the daily proxy changes all of them, so they cannot take
    part in a before/after comparison. Everything else is left as it was: a
    changed port, listener address, profile, action or saved configuration is
    still a difference.
    """
    lines = []
    for line in dump.splitlines():
        # The client count and the byte counters are the state/running/traffic
        # lines' own; a saved profile name that happens to look like one is
        # configuration and stays.
        if _COUNTER_LINE.match(line) is not None:
            line = _CLIENTS.sub(r"\g<key><clients>", line)
            line = _BYTES.sub(r"\g<key> <bytes>", line)
        line = _RETRY.sub("retrying <when>", line)
        line = _EPOCH.sub(r"\g<key><time>", line)
        line = _TIMESTAMP.sub(r"\g<key><time>", line)
        lines.append(line)
    return "\n".join(lines)


class SelectionError(ValueError):
    """``PHONE_LIVE_ONLY`` named something no step answers to."""

    def __init__(self, only: str) -> None:
        super().__init__(only)
        self.only = only


@dataclass(frozen=True)
class Paths:
    """Where one run's evidence and the shared history live."""

    root: Path
    run_id: str
    artifacts: Path
    timings: Path
    timings_full: Path
    timings_partial: Path
    checks: Path
    input: Path
    uplink: Path
    failures: Path
    run_settings: Path

    @classmethod
    def from_env(
        cls,
        env: dict[str, str],
        root: Path,
        run_id: str,
        only: str,
    ) -> "Paths":
        artifacts = Path(
            env.get("PHONE_LIVE_ARTIFACTS") or root / "result-live" / run_id
        )
        timings_full = Path(
            env.get("PHONE_LIVE_TIMINGS") or root / "result-live" / evidence.TIMINGS
        )
        timings_partial = Path(
            env.get("PHONE_LIVE_TIMINGS_PARTIAL")
            or timings_full.with_name(timings_full.stem + "-partial.csv")
        )
        timings = timings_partial if only else timings_full
        return cls(
            root=root,
            run_id=run_id,
            artifacts=artifacts,
            timings=timings,
            timings_full=timings_full,
            timings_partial=timings_partial,
            checks=Path(env.get("PHONE_LIVE_CHECKS") or artifacts / evidence.CHECKS),
            input=artifacts / evidence.INPUT,
            uplink=Path(env.get("PHONE_LIVE_UPLINK") or artifacts / evidence.UPLINK),
            failures=artifacts / evidence.FAILURES,
            run_settings=artifacts / evidence.RUN_SETTINGS,
        )


def utc_run_id(now_ms: int | None = None) -> str:
    moment = (
        datetime.now(timezone.utc)
        if now_ms is None
        else datetime.fromtimestamp(now_ms / 1000.0, timezone.utc)
    )
    return moment.strftime("%Y%m%dT%H%M%SZ")


def utc_iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def normalize_only(value: str) -> str:
    """The shell's ``sed``: trim around the list and around each comma."""
    return ",".join(part.strip() for part in value.split(",")).strip()


def wanted_steps(only: str) -> list[Step]:
    """The steps a run asked for, including the preamble's unlock and install."""
    if not only:
        return list(STEPS)
    parts = [part.strip() for part in only.split(",")]
    matched = sum(1 for item in STEPS if item.name in parts)
    if matched != len(parts):
        raise SelectionError(only)
    return [
        item
        for item in STEPS
        if item.name in parts or item.name in ("unlock", "install")
    ]


def unmet_preconditions(selected: Sequence[Step]) -> list[tuple[str, str]]:
    """The selected steps' documented needs that the same selection omits."""
    names = {item.name for item in selected}
    return [
        (item.name, need)
        for item in selected
        for need in item.needs
        if need not in names
    ]


def eta_order(only: str) -> list[str]:
    """What the plan prices: the steps this run will take, preamble included."""
    order: list[str] = []
    for item in STEPS:
        if item.name not in ("unlock", "install") and only and item.name not in [
            part.strip() for part in only.split(",")
        ]:
            continue
        order.append(item.name)
        # The preamble runs after install, and only a filtered run pays for it.
        if item.name == "install" and only:
            order.append("preamble")
    return order


def build_plan(
    paths: Paths,
    only: str,
    env: dict[str, str],
) -> tuple[list[str], dict[str, int], eta.Plan]:
    """The plan the run prints before its first step, with no phone involved."""
    order = eta_order(only)
    runs = int(env.get("PHONE_LIVE_ETA_RUNS", eta.DEFAULT_RUNS) or eta.DEFAULT_RUNS)
    is_full = paths.timings == paths.timings_full
    medians = eta.load(paths.timings, runs, full=is_full)
    borrowed = eta.fallback(medians)
    seeded = False
    if borrowed is None and paths.timings != paths.timings_full:
        # Nothing filtered has been timed yet: the full run's medians are the
        # only numbers there are, and a guess is worth more than "?". They seed
        # the plan, marked as borrowed like any other guess.
        medians = eta.load(paths.timings_full, runs, full=True)
        seeded = True
        borrowed = eta.fallback(medians)
    marked: list[str] = list(order) if seeded else []
    estimate, marked = eta.prices(order, medians, borrowed, borrowed=marked)
    plan = eta.plan(order, estimate=estimate, borrowed=marked)
    return order, estimate, plan


class Driver:
    """One run: its verdicts, its evidence and the phone it drives."""

    def __init__(
        self,
        *,
        env: dict[str, str] | None = None,
        root: str | os.PathLike[str] | None = None,
        only: str | None = None,
        run_id: str | None = None,
        artifacts: str | os.PathLike[str] | None = None,
        phone: Phone | None = None,
        serial: str | None = None,
        out: TextIO | None = None,
        err: TextIO | None = None,
        now_ms=None,
        sleep=None,
    ) -> None:
        self.env = dict(os.environ if env is None else env)
        self.root = Path(root) if root is not None else ROOT
        self.out = out or sys.stdout
        self.err = err or sys.stderr
        self.now_ms = now_ms or (lambda: int(time.time() * 1000))
        self.sleep = sleep or time.sleep
        self._started_ms = self.now_ms()
        self.only = normalize_only(only if only is not None else self.env.get("PHONE_LIVE_ONLY", ""))
        self.run_id = run_id or utc_run_id()
        paths = Paths.from_env(self.env, self.root, self.run_id, self.only)
        if artifacts is not None:
            artifacts_path = Path(artifacts)
            paths = Paths(
                root=paths.root,
                run_id=paths.run_id,
                artifacts=artifacts_path,
                timings=paths.timings,
                timings_full=paths.timings_full,
                timings_partial=paths.timings_partial,
                checks=artifacts_path / evidence.CHECKS,
                input=artifacts_path / evidence.INPUT,
                uplink=artifacts_path / evidence.UPLINK,
                failures=artifacts_path / evidence.FAILURES,
                run_settings=artifacts_path / evidence.RUN_SETTINGS,
            )
        self.paths = paths

        self.apk = Path(
            self.env.get("PHONE_APP_APK")
            or self.env.get("PROXY_APP_APK")
            or self.root / "build" / "phone-link-proxy-test.apk"
        )
        self.port = int(
            self.env.get("PHONE_APP_PORT")
            or self.env.get("PROXY_APP_PORT")
            or 18080
        )
        self.pkg = self.env.get("PHONE_PROXY_PKG", "org.phonelink.proxy.test")
        self.class_name = CLASS
        self.res = CLASS
        self.service = f"{self.pkg}/{CLASS}.ProxyService"
        self.activity = f"{self.pkg}/{CLASS}.MainActivity"
        self.stable_pkg = self.env.get("PHONE_STABLE_PKG", "org.phonelink.proxy")
        self.stable_service = f"{self.stable_pkg}/{CLASS}.ProxyService"
        self.user_name = USER_NAME
        self.password = PASSWORD
        self.tunnel_url = self.env.get(
            "PHONE_LIVE_TUNNEL_URL", "https://example.com"
        )
        self.capture_apk = Path(
            self.env.get("PROXY_CAPTURE_APK")
            or self.root / "build" / "capture.apk"
        )
        self.capture_pkg = self.env.get(
            "PROXY_CAPTURE_PKG", "org.phonelink.capture"
        )
        self.capture_dir = f"/sdcard/Android/data/{self.capture_pkg}/files"
        self.devicetest_apk = Path(
            self.env.get("PROXY_DEVICETEST_APK")
            or self.root / "build" / "devicetest.apk"
        )
        self.devicetest_pkg = self.env.get(
            "PROXY_DEVICETEST_PKG", "org.phonelink.proxytest"
        )
        self.pictures = Path(
            self.env.get("PHONE_LIVE_PICTURES")
            or self.root / "tests" / "live" / "pictures.py"
        )
        self.pictures_budget = float(
            self.env.get("PHONE_LIVE_PICTURES_BUDGET", "90") or 90
        )
        self.keep_app = bool(self.env.get("KEEP_APP"))
        self.eta_on = self.env.get("PHONE_LIVE_ETA", "1") == "1"
        self.eta_every = float(self.env.get("PHONE_LIVE_ETA_EVERY", "15") or 15)
        self.eta_runs = int(
            self.env.get("PHONE_LIVE_ETA_RUNS", eta.DEFAULT_RUNS)
            or eta.DEFAULT_RUNS
        )

        self.phone: Phone | None = phone
        self.serial = serial or self.env.get("PHONE_SERIAL", "")
        self.ssid = ""
        self.address = ""
        self.app_version = ""
        self.stable_before = ""

        self.step_name = ""
        self.step_start = 0
        self.step_pass = 0
        self.step_fail = 0
        self.passed = 0
        self.failed = 0
        self.steps_run = 0
        self.partial = bool(self.only)
        self.finished = False
        self.last_check = ""
        self.failure_count = 0
        self.failure_ns: str = ""
        self.step_start_ns = ""
        self.step_failure_rows: list[tuple[int, str]] = []

        self.eta_state = ""
        self.eta_order: list[str] = []
        self.eta_estimate: dict[str, int] = {}
        self.eta_planned = 0
        self.eta_thread: threading.Thread | None = None
        self.eta_stop = threading.Event()

        self.evidence_open = False
        self._cleaned = False
        self._ticker: eta.Ticker | None = None

    # -- setup ---------------------------------------------------------

    def open_evidence(self) -> None:
        self.paths.artifacts.mkdir(parents=True, exist_ok=True)
        self.paths.timings.parent.mkdir(parents=True, exist_ok=True)
        for path, header in (
            (self.paths.checks, evidence.CHECKS_HEADER),
            (self.paths.input, evidence.INPUT_HEADER),
            (self.paths.uplink, evidence.UPLINK_HEADER),
            (self.paths.failures, evidence.FAILURES_HEADER),
        ):
            path.write_text(header + "\n", encoding="utf-8")
        self.evidence_open = True

    def prepare(self) -> None:
        """Find the phone, check the APK, read Wi-Fi and open the evidence."""
        serial = self.serial or self.first_device()
        if not serial:
            print("no phone attached (see adb devices)", file=self.err)
            raise SystemExit(2)
        if not self.apk.is_file():
            print(f"no APK at {self.apk}", file=self.err)
            print("build it first: nix develop -c ./build.sh", file=self.err)
            raise SystemExit(2)
        self.serial = serial
        self.open_evidence()
        if self.phone is None:
            self.phone = Phone(
                self.serial,
                self.paths.artifacts,
                pkg=self.pkg,
                res=self.res,
                service=self.service,
                activity=self.activity,
                capture_pkg=self.capture_pkg,
                capture_dir=self.capture_dir,
                capture_apk=self.capture_apk,
                devicetest_pkg=self.devicetest_pkg,
                stable_pkg=self.stable_pkg,
                env=self._phone_env(),
                sleep=self.sleep,
                now_ms=self.now_ms,
            )
        self.adb_link()
        self.address, self.ssid = self.phone.wifi_link()
        if not self.address or not self.ssid:
            print(
                "the phone needs a Wi-Fi client link for this harness "
                f"(address={self.address or 'none'} ssid={self.ssid or 'none'})",
                file=self.err,
            )
            raise SystemExit(2)
        print(
            f'phone {self.serial} on "{self.ssid}" at {self.address}, '
            f"port {self.port}",
            file=self.out,
        )
        if self.only:
            print(
                f"a partial run: only {self.only}, and the preamble every step assumes",
                file=self.out,
            )
        self.write_run_settings()
        self.start_eta()

    def _phone_env(self) -> dict[str, str]:
        env = dict(self.env)
        # The shell read UNLOCK; the README names PHONE_UNLOCK. Accept both.
        if "PHONE_UNLOCK" in env and "UNLOCK" not in env:
            env["UNLOCK"] = env["PHONE_UNLOCK"]
        return env

    def first_device(self) -> str:
        result = self._local(["adb", "devices"], timeout=30)
        for line in result.stdout.splitlines():
            fields = line.split()
            if len(fields) >= 2 and fields[1] == "device":
                return fields[0]
        return ""

    def adb_link(self) -> None:
        """A port that rotated is not a lost phone; say which one it is."""
        assert self.phone is not None
        result = self.phone.phone("get-state")
        state = (result.out + result.err).splitlines()
        first = state[0] if state else ""
        if first == "device":
            return
        found = self._local(
            ["timeout", "20", "avahi-browse", "-rtp", "_adb-tls-connect._tcp"],
            timeout=25,
        ).stdout
        endpoint = ""
        for line in found.splitlines():
            fields = line.split(";")
            if (
                len(fields) > 8
                and fields[0] == "="
                and fields[2] == "IPv4"
                and fields[7]
                and fields[8].isdigit()
            ):
                endpoint = f"{fields[7]}:{fields[8]}"
                break
        if endpoint and endpoint != self.serial:
            self._local(["adb", "connect", endpoint], timeout=30)
            check = self._local(["adb", "-s", endpoint, "get-state"], timeout=30)
            if check.stdout.splitlines()[:1] == ["device"]:
                print(
                    f"the phone moved to {endpoint}, {self.serial} no longer answers",
                    file=self.out,
                )
                self.serial = endpoint
                self.phone.serial = endpoint
                return
        print(
            f'the adb link is gone: "{first}" said "{self.serial}"',
            file=self.err,
        )
        if endpoint:
            print(
                f"  it advertises {endpoint}, and that does not answer either: wireless",
                file=self.err,
            )
            print(
                "  debugging was just switched, or the phone left this network",
                file=self.err,
            )
        elif found.lstrip().startswith("+"):
            print(
                "  adbd is advertised with no address in its record, which is wireless",
                file=self.err,
            )
            print("  debugging switched off on the phone", file=self.err)
        else:
            print(
                "  nothing on this network advertises _adb-tls-connect: the phone is",
                file=self.err,
            )
            print(
                "  off, elsewhere, or its wireless debugging is off", file=self.err
            )
        print(
            "  a cable and phone-adb-wifi turn it back on without the screen",
            file=self.err,
        )
        raise SystemExit(2)

    def _local(
        self, argv: Sequence[str], *, timeout: float | None = 60
    ) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                list(argv),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=timeout,
                check=False,
                env=self.env,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            return subprocess.CompletedProcess(list(argv), 127, "", str(error))

    def version_text(self) -> str:
        try:
            return (self.root / "version").read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    # -- verdicts ------------------------------------------------------

    def _caller(self):
        return inspect.currentframe().f_back.f_back

    def _relative(self, filename: str) -> str:
        try:
            return str(Path(filename).resolve().relative_to(self.root.resolve()))
        except (ValueError, OSError):
            return filename.lstrip("./")

    def _checks_row(self, verdict: str, claim: str, frame) -> None:
        file = self._relative(frame.f_code.co_filename)
        evidence.append_check(
            self.paths.checks,
            run=self.run_id,
            step=self.step_name,
            verdict=verdict,
            file=file,
            line=frame.f_lineno,
            function=frame.f_code.co_name,
            decided_ms=self.now_ms(),
            claim=claim,
        )

    def _verdict(
        self,
        claim: str,
        passed: bool,
        *,
        note: str = "",
        expected: str | None = None,
        actual: str | None = None,
        frame,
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
        self,
        claim: str,
        expected,
        actual,
        note: str = "",
        *,
        expected_detail: str | None = None,
        actual_detail: str | None = None,
    ) -> bool:
        frame = self._caller()
        passed = actual == expected
        self._verdict(
            claim,
            passed,
            note=note,
            expected=expected_detail
            if expected_detail is not None
            else _show(expected),
            actual=actual_detail if actual_detail is not None else _show(actual),
            frame=frame,
        )
        return passed

    def contains(
        self,
        claim: str,
        needle,
        haystack: str,
        note: str = "",
        *,
        expected_detail: str | None = None,
    ) -> bool:
        frame = self._caller()
        if hasattr(needle, "search"):
            passed = needle.search(haystack or "") is not None
            wanted = expected_detail or f"a match for {needle.pattern!r}"
        else:
            passed = needle in (haystack or "")
            wanted = expected_detail or f"{needle!r} in the answer"
        self._verdict(
            claim,
            passed,
            note=note,
            expected=wanted,
            actual=(haystack or "")[-400:],
            frame=frame,
        )
        return passed

    def prefix(
        self,
        claim: str,
        actual: str | None,
        prefixes: Iterable[str],
        note: str = "",
    ) -> bool:
        frame = self._caller()
        options = tuple(prefixes)
        passed = actual is not None and any(
            actual.startswith(option) for option in options
        )
        self._verdict(
            claim,
            passed,
            note=note,
            expected="one of " + ", ".join(repr(option) for option in options),
            actual=_show(actual),
            frame=frame,
        )
        return passed

    def pass_(self, claim: str, note: str = "") -> None:
        self._verdict(claim, True, note=note, frame=self._caller())

    def fail(
        self,
        claim: str,
        expected: str | None = None,
        actual: str | None = None,
    ) -> None:
        # A failure always says what was wanted and what happened, even when the
        # caller only knows that a control was not reachable.
        self._verdict(
            claim,
            False,
            expected=expected if expected is not None else "the claim to hold",
            actual=actual if actual is not None else "it did not",
            frame=self._caller(),
        )

    def regex(self, pattern: str, text: str) -> bool:
        return re.search(pattern, text or "", re.MULTILINE) is not None

    # -- a failure's place in the recording ----------------------------

    def record_failure(self) -> None:
        phone = self.phone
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
        phone = self.phone
        if phone is None or not getattr(phone, "capture_dumps", False):
            return
        if self.failure_ns:
            clock = format(int(self.failure_ns) / 1e9, ".2f")
        else:
            clock = phone.shell("cut", "-d' '", "-f1", "/proc/uptime")
        actions = "|".join(
            phone.shell("tail", "-n", "3", f"{self.capture_dir}/actions.csv")
            .replace("\r", "")
            .splitlines()
        )
        captures = "|".join(
            phone.shell("tail", "-n", "2", f"{self.capture_dir}/ui-index.csv")
            .replace("\r", "")
            .splitlines()
        )
        events = "|".join(
            phone.shell("tail", "-n", "2", f"{self.capture_dir}/events.csv")
            .replace("\r", "")
            .splitlines()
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

    # -- step timing and settings -------------------------------------

    def timing_row(
        self,
        step: str,
        seconds: str,
        passed: int,
        failed: int,
        status: str,
    ) -> None:
        evidence.append_timing(
            self.paths.timings, self.run_id, step, seconds, passed, failed, status
        )

    def step(self, name: str) -> None:
        self.flush_step()
        self.step_name = name
        self.step_start = self.now_ms()
        self.step_start_ns = ""
        if self.phone is not None and getattr(
            self.phone, "screenstream_recording", False
        ):
            ns = self.phone.device_ns()
            if ns is not None:
                self.step_start_ns = str(ns)
        print(f"\n== {name}", file=self.out)
        self.eta_mark(name, self.step_start)

    def flush_step(self) -> None:
        if not self.step_name:
            return
        seconds = format((self.now_ms() - self.step_start) / 1000.0, ".1f")
        self.timing_row(
            self.step_name,
            seconds,
            self.step_pass,
            self.step_fail,
            "ok" if self.step_fail == 0 else "failed",
        )
        if self.step_failure_rows:
            end_ns = "0"
            if self.phone is not None:
                ns = self.phone.device_ns()
                if ns is not None:
                    end_ns = str(ns)
            for check, fail_ns in self.step_failure_rows:
                evidence.append_failure(
                    self.paths.failures,
                    check,
                    self.step_name,
                    int(self.step_start_ns or 0),
                    int(fail_ns),
                    int(end_ns),
                )
            self.step_failure_rows = []
        self.step_name = ""
        self.step_pass = 0
        self.step_fail = 0

    def write_run_settings(self) -> None:
        if not self.evidence_open:
            return
        kind = "filtered" if self.only else "full"
        started = utc_iso(self._run_start_ms()) if self._run_start_ms() else ""
        status = "unknown"
        seconds = ""
        inside = self.passed + self.failed
        if self.finished:
            status = "ok" if self.failed == 0 else "failed"
            seconds = format(
                (self.now_ms() - self._run_start_ms()) / 1000.0, ".1f"
            )
        lines = [
            "key,value",
            f"kind,{kind}",
        ]
        if self.only:
            lines.append(f'steps_asked,"{self.only.replace(chr(34), chr(34) * 2)}"')
        lines.extend(
            [
                f"started,{started}",
                f'device,"{_quote(self.serial)}"',
                f'ssid,"{_quote(self.ssid)}"',
                f"address,{self.address}",
                f"port,{self.port}",
                f'app_build,"{_quote(self.app_version)}"',
                f"capture,{0 if self.env.get('PHONE_LIVE_CAPTURE') == '0' else 1}",
                f'tunnel_url,"{_quote(self.tunnel_url)}"',
                f"checks,{inside}",
            ]
        )
        if kind == "filtered":
            lines.append("status,partial")
        else:
            lines.append(f"status,{status}")
        if seconds:
            lines.append(f"seconds,{seconds}")
        if kind == "full":
            lines.append(f"passed,{self.passed}")
            lines.append(f"failed,{self.failed}")
        self.paths.run_settings.write_text(
            "\n".join(lines) + "\n", encoding="utf-8"
        )

    def _run_start_ms(self) -> int:
        return getattr(self, "_started_ms", 0)

    # -- ETA -----------------------------------------------------------

    def start_eta(self) -> None:
        if not self.eta_on:
            return
        order, estimate, plan = build_plan(self.paths, self.only, self.env)
        self.eta_order = order
        self.eta_estimate = estimate
        self.eta_planned = plan.total_ms
        print(plan.text, end="", file=self.out)
        handle, path = tempfile.mkstemp(prefix="live-eta-")
        os.close(handle)
        self.eta_state = path
        self.eta_stop = threading.Event()
        self._ticker = eta.Ticker(
            path, self.eta_every, out=self.out, stop=self.eta_stop
        )
        self.eta_thread = threading.Thread(target=self._ticker.run, daemon=True)
        self.eta_thread.start()

    def eta_mark(self, name: str, started_ms: int) -> None:
        if not self.eta_state:
            return
        eta.write_mark(
            self.eta_state,
            self.eta_order,
            self.eta_estimate,
            name,
            started_ms,
        )

    def stop_eta(self) -> None:
        if self.eta_thread is not None:
            self.eta_stop.set()
            self.eta_thread.join(timeout=2)
            self.eta_thread = None
        if self.eta_state:
            for suffix in ("", ".part"):
                try:
                    Path(self.eta_state + suffix).unlink()
                except OSError:
                    pass
            self.eta_state = ""

    # -- the phone edge: adb, broadcasts and the panel -----------------

    def shell(self, *args) -> str:
        assert self.phone is not None
        return self.phone.shell(*args)

    def shell_result(self, *args):
        assert self.phone is not None
        return self.phone.shell_result(*args)

    def logcat(self, *args) -> str:
        return self.shell("logcat", *args)

    def dumpsys(self) -> str:
        return self.dumpsys_service(self.service)

    def dumpsys_service(self, service: str) -> str:
        return self.shell("dumpsys", "activity", "service", service)

    def dumpsys_services(self) -> str:
        return self.shell("dumpsys", "activity", "services", self.pkg)

    def install(self, apk: str | os.PathLike[str], *args) -> bool:
        assert self.phone is not None
        return self.phone.phone("install", *args, str(apk)).code == 0

    def uninstall(self, package: str) -> None:
        assert self.phone is not None
        self.phone.phone("uninstall", package)

    def package_version(self) -> str | None:
        assert self.phone is not None
        return self.phone.package_version()

    def egress_line(self) -> str:
        for line in self.dumpsys().splitlines():
            match = re.match(r"^ *egress {6}(.*)$", line)
            if match is not None:
                return match.group(1)
        return ""

    def traffic_line(self) -> str:
        return "\n".join(
            line for line in self.dumpsys().splitlines() if "traffic " in line
        )

    def first_match(self, pattern: str) -> str:
        for line in self.dumpsys().splitlines():
            match = re.search(pattern, line)
            if match is not None:
                return match.group(1) if match.groups() else match.group(0)
        return ""

    def saved_lines(self, needle: str = "  saved  ") -> str:
        lines = self.dumpsys().splitlines()
        for index, line in enumerate(lines):
            if needle in line:
                return "\n".join(lines[index:])
        return ""

    def saved_profiles(self) -> list[str]:
        """Every saved profile's name, whether the service is running or not.

        The service's own dump is the fast path while it is alive: its
        ``saved`` block names every profile. A stopped service prints no block
        at all, so the store's non-secret ``saved_index`` in ``state.txt`` is
        next; it is the app's answer for exactly that case. The list's
        ``card_name`` values are the last resort, because a dump carries only
        the cards on screen.
        """
        block = self.saved_lines()
        if block:
            return re.findall(
                r'^ *\|? *saved +"([^"]*)"', block, re.MULTILINE
            )
        stored = self.stored_profiles()
        if stored is not None:
            return stored
        return self.card_names()

    def stored_profiles(self) -> list[str] | None:
        """The saved names in ``state.txt``, or None when the file is absent."""
        if self.phone is None:
            return None
        text = self.shell(
            "cat", f"/sdcard/Android/data/{self.pkg}/files/state.txt"
        )
        if "saved_index_version" not in text:
            return None
        names = []
        for line in text.splitlines():
            fields = line.split()
            if len(fields) < 2 or fields[0] != "saved_index":
                continue
            if fields[1] == "none":
                continue
            names.append(_base64_text(fields[1]))
        return names

    def card_names(self) -> list[str]:
        """The names on the currently dumped list, in the order it shows them."""
        phone = self.phone
        if phone is None:
            return []
        screen = phone.ui_screen()
        if screen is None:
            return []
        return [
            node.text
            for node in screen.by_resource_id("card_name")
            if node.text
        ]

    def right_now(self) -> str:
        lines = self.dumpsys().splitlines()
        start = None
        for index, line in enumerate(lines):
            if "Right now" in line:
                start = index
                break
        if start is None:
            return ""
        for end in range(start, len(lines)):
            if "  saved" in lines[end]:
                return "\n".join(lines[start : end + 1])
        return "\n".join(lines[start:])

    def count_running(self, block: str) -> int:
        return sum(
            1 for line in block.splitlines() if re.match(r"^ *running", line)
        )

    def running_contains(self, block: str, needle: str) -> bool:
        return any(
            needle in line
            for line in block.splitlines()
            if re.match(r"^ *running", line)
        )

    def leftover_profiles(self) -> list[str]:
        return sorted(
            {
                name.strip('"')
                for name in re.findall(r'"harness-[0-9a-z-]*"', self.dumpsys())
            }
        )

    def start_proxy(self, *args) -> None:
        self.shell(
            "am", "start-foreground-service", "-n", self.service, "-a", START, *args
        )

    def service_running(self) -> bool:
        """The service answered its own dump, not the shell's no-match."""
        return "No services match" not in self.dumpsys()

    def wait_service(self, running: bool, milliseconds: int = 2000) -> bool:
        """Wait for the service to be gone, or up, without failing the step."""
        deadline = time.monotonic() + milliseconds / 1000
        while True:
            if self.service_running() == running:
                return True
            if time.monotonic() >= deadline:
                return False
            self.sleep(0.2)

    def stop_service(self) -> None:
        self.shell(
            "am", "start-foreground-service", "-n", self.service, "-a", STOP
        )

    def start_app(self, *args) -> None:
        """A start that replaces everything a previous step left behind."""
        self.stop_service()
        # The stop is asynchronous: `am` returns before the service has gone,
        # and a start issued in between can be dropped with it. The tile step
        # found "No services match" five seconds after its start_app (run
        # 20261129T115815Z) while the activity was alive and the radios stored.
        # Settle each transition instead of assuming the shell waited.
        self.wait_service(running=False)
        self.start_proxy(
            "--ei", "port", str(self.port),
            "--es", "user", self.user_name,
            "--es", "password", self.password,
            "--ez", "anonymous", "false",
            *args,
        )
        self.wait_service(running=True)

    def start_profile_broadcast(self, name: str, *extra) -> None:
        self.start_proxy("--es", "profile", name, *extra)

    def stop_profile_broadcast(self, name: str) -> None:
        self.shell(
            "am", "start-foreground-service", "-n", self.service, "-a", STOP,
            "--es", "profile", name,
        )

    def rename_profile_by_adb(self, old: str, new: str) -> None:
        self.shell(
            "am", "start-foreground-service", "-n", self.service,
            "-a", "org.phonelink.proxy.action.RENAME_PROFILE",
            "--es", "profile", old, "--es", "to", new,
        )

    def save_profile(self, name: str) -> bool:
        assert self.phone is not None
        result = self.phone.shell_result(
            "am", "start-foreground-service", "-n", self.service,
            "-a", "org.phonelink.proxy.action.SAVE_PROFILE",
            "--es", "profile", name,
        )
        self.sleep(2)
        return result.code == 0

    def delete_profile_by_adb(self, name: str, *, pause: bool = True) -> None:
        assert self.phone is not None
        self.phone.shell_result(
            "am", "start-foreground-service", "-n", self.service,
            "-a", "org.phonelink.proxy.action.DELETE_PROFILE",
            "--es", "profile", name,
        )
        if pause:
            self.sleep(2)

    def foreground(self) -> bool:
        assert self.phone is not None
        return self.phone.service_foreground()

    def wait_foreground(self) -> bool:
        for _ in range(20):
            if self.foreground():
                return True
            self.sleep(0.5)
        return False

    def panel_opens(self) -> bool:
        assert self.phone is not None
        self.phone.shell("am", "start", "-W", "-n", self.activity)
        self.phone.settle()
        if not self.phone.activity_up():
            return False
        return self.pkg not in self.logcat("-d", "-b", "crash")

    def panel_checked(self, resource_id: str) -> str | None:
        if not self.sequence(f"scroll-to id={resource_id} 8000"):
            return None
        screen = self.phone.ui_screen() if self.phone is not None else None
        if screen is None:
            return None
        node = screen.first(resource_id=resource_id)
        if node is None:
            return None
        return "yes" if node.attrib.get("checked") == "true" else "no"

    def panel_tab(self, page: str) -> bool:
        anchors = {"listener": "port", "service": "auto_start", "log": "traffic"}
        anchor = anchors.get(page)
        if anchor is None:
            return False
        for _ in range(3):
            self.ui_tap_id(f"tab_{page}")
            self.sequence("scroll-top")
            if self.ui_has(anchor):
                return True
            self.wait_change(500)
        return False

    def panel_auto_start_checked(self) -> bool:
        return self.panel_tab("service") and self.panel_checked("auto_start") == "yes"

    def ui_has(self, resource_id: str) -> bool:
        phone = self.phone
        if phone is None:
            return False
        screen = phone.ui_screen()
        return screen is not None and screen.has_resource_id(resource_id)

    def ui_has_text(self, text: str) -> bool:
        return text in self.ui_dump_text()

    def ui_dump_text(self) -> str:
        if self.phone is None:
            return ""
        return self.phone.ui_dump() or ""

    def system_window_has(self, text: str, milliseconds: int = 3000) -> bool:
        if self.phone is None:
            return False
        return self.phone.system_window_has(text, milliseconds)

    def system_window_opened(self, milliseconds: int = 3000) -> bool:
        if self.phone is None:
            return False
        return self.phone.system_window_opened(milliseconds)

    def system_dialog_package(self, milliseconds: int = 3000) -> str:
        if self.phone is None:
            return ""
        return self.phone.system_dialog_package(milliseconds)

    def system_window_package(self) -> str:
        if self.phone is None:
            return ""
        return self.phone.system_window_package()

    def app_dialog_dump(
        self, title: str, button: str = "", milliseconds: int = 3000
    ) -> str:
        if self.phone is None:
            return ""
        return self.phone.app_dialog_dump(title, button, milliseconds)

    def ui_text(self, resource_id: str) -> str:
        if self.phone is None:
            return ""
        return self.phone.ui_text(resource_id)

    def ui_text_seek(self, resource_id: str) -> str | None:
        if self.phone is None:
            return None
        return self.phone.ui_text_seek(resource_id)

    def ui_tap_id(self, resource_id: str) -> bool:
        if self.phone is None:
            return False
        return self.phone.ui_tap_id(resource_id)

    def card_state(self, name: str) -> str:
        if self.phone is None:
            return ""
        return self.phone.card_state(name)

    def card_toggle(self, name: str) -> bool:
        if self.phone is None:
            return False
        return self.phone.card_toggle(name)

    def card_named(self, name: str) -> bool:
        phone = self.phone
        if phone is None:
            return False
        screen = phone.ui_screen()
        if screen is None:
            return False
        return any(
            node.text == name for node in screen.by_resource_id("card_name")
        )

    def panel_where(self) -> None:
        if self.phone is not None:
            self.phone.panel_where(out=self.out)

    def open_panel(self) -> bool:
        if self.phone is None:
            return False
        return self.phone.open_panel()

    def panel_home(self) -> bool:
        if self.phone is None:
            return False
        return self.phone.panel_home()

    def panel_open(self, name: str) -> bool:
        if self.phone is None:
            return False
        return self.phone.panel_open(name)

    def panel_tap(self, resource_id: str) -> bool:
        if self.phone is None:
            return False
        return self.phone.panel_tap(resource_id)

    def panel_toggle(self) -> bool:
        if self.phone is None:
            return False
        return self.phone.panel_toggle()

    def menu_pick(self, text: str) -> bool:
        if self.phone is None:
            return False
        return self.phone.menu_pick(text)

    def sequence(self, script: str) -> bool:
        if self.phone is None:
            return False
        return self.phone.sequence(script)

    def wait_for(self, needle: str, milliseconds: int = 3000) -> bool:
        if self.phone is None:
            return False
        return self.phone.wait_for(needle, milliseconds)

    def wait_gone(self, needle: str, milliseconds: int = 3000) -> bool:
        if self.phone is None:
            return False
        return self.phone.wait_gone(needle, milliseconds)

    def wait_change(self, milliseconds: int = 2000) -> bool:
        if self.phone is None:
            return False
        return self.phone.wait_change(milliseconds)

    def settle(self, quiet_ms: int = 250) -> bool:
        if self.phone is None:
            return False
        return self.phone.settle(quiet_ms)

    def back(self) -> bool:
        if self.phone is None:
            return False
        return self.phone.back()

    def home(self) -> bool:
        if self.phone is None:
            return False
        return self.phone.home()

    def watch_dump(self, pattern: str, milliseconds: int = 5000) -> bool:
        if self.phone is None:
            return False
        return self.phone.watch_dump(pattern, milliseconds)

    def keyguard_showing(self) -> bool:
        if self.phone is None:
            return False
        return self.phone.keyguard_showing()

    def unlock_phone(self) -> bool:
        if self.phone is None:
            return False
        return self.phone.unlock_phone()

    def quiet_autofill(self) -> None:
        if self.phone is not None:
            self.phone.quiet_autofill()

    def quiet_play_protect(self) -> None:
        if self.phone is not None:
            self.phone.quiet_play_protect()

    def capture_start(self) -> bool:
        if self.phone is None:
            return False
        return self.phone.capture_start()

    def start_capture(self) -> bool:
        if self.phone is None:
            return False
        return self.phone.start_capture(out=self.out)

    def stop_capture(self) -> None:
        if self.phone is not None:
            self.phone.stop_capture()

    def battery_exempt(self) -> bool:
        return "org.phonelink.proxy" in self.shell(
            "cmd", "deviceidle", "whitelist"
        )

    def device_checks(self, first: str, second: str) -> None:
        assert self.phone is not None
        result = self.phone.shell_result(
            "am", "instrument", "-w", "-e", "first", first,
            "-e", "second", second, f"{self.devicetest_pkg}/.PanelTests",
        )
        output = result.out + result.err
        claim = verdict = detail = ""
        seen = 0
        for raw in output.splitlines():
            line = raw.lstrip()
            if line.startswith("INSTRUMENTATION_STATUS: "):
                body = line[len("INSTRUMENTATION_STATUS: ") :]
                key, _, value = body.partition("=")
                if key == "check":
                    claim = value
                elif key == "verdict":
                    verdict = value
                elif key == "detail":
                    detail = value
            elif line.startswith("INSTRUMENTATION_STATUS_CODE:"):
                if claim:
                    if verdict == "pass":
                        self.expect(claim, True, True)
                    else:
                        self.fail(
                            claim,
                            expected="the page check's verdict to be pass",
                            actual=detail or verdict or "no verdict",
                        )
                    seen += 1
                claim = verdict = detail = ""
        if seen == 0:
            first_lines = " ".join(output.splitlines()[:2])
            self.fail(
                "the phone runs the page checks",
                expected="at least one INSTRUMENTATION_STATUS block",
                actual=first_lines or "the instrumentation said nothing",
            )

    def tile_click(self) -> None:
        self.shell("cmd", "statusbar", "expand-settings")
        self.sleep(2)
        self.shell(
            "cmd", "statusbar", "click-tile", f"{self.pkg}/{self.class_name}.ProxyTile"
        )

    def wait_anonymous(self, want: str) -> bool:
        for _ in range(15):
            result = self._curl(
                [
                    "-sS", "-m", "3", "-o", "/dev/null",
                    "--socks5-hostname", f"{self.address}:{self.port}",
                    "https://example.com",
                ]
            )
            free = "yes" if result.returncode == 0 else "no"
            if free == want:
                if want == "no" and not self.through_proxy():
                    self.sleep(1)
                    continue
                return True
            self.sleep(1)
        return False

    # -- the tunnel ----------------------------------------------------

    def _curl(self, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return self._local(["curl", *args], timeout=30)

    def through(self, port: int, user: str, password: str) -> bool:
        result = self._curl(
            [
                "-sS", "-m", "15", "-o", "/dev/null", "-w", "%{http_code}",
                "--socks5-hostname", f"{user}:{password}@{self.address}:{port}",
                self.tunnel_url,
            ]
        )
        return result.returncode == 0 and result.stdout.strip() == "200"

    def through_proxy(self) -> bool:
        return self.through(self.port, self.user_name, self.password)

    def closed(self, port: int) -> bool:
        result = self._curl(
            [
                "-sS", "-m", "5", "-o", "/dev/null",
                "--socks5-hostname", f"{self.address}:{port}",
                "https://example.com",
            ]
        )
        return result.returncode == 7

    def port_closed(self) -> bool:
        return self.closed(self.port)

    def tunnel_check(
        self,
        claim: str,
        port: int | None = None,
        user: str | None = None,
        password: str | None = None,
    ) -> None:
        """A 200 through the tunnel, allowing for an asynchronous listener start."""
        port = self.port if port is None else port
        user = self.user_name if user is None else user
        password = self.password if password is None else password
        attempts = max(1, int(TUNNEL_BUDGET_MS / TUNNEL_POLL_MS))
        tunnel = False
        for attempt in range(attempts):
            if self.through(port, user, password):
                tunnel = True
                break
            if attempt + 1 < attempts:
                self.sleep(TUNNEL_POLL_MS / 1000.0)
        if tunnel:
            self.pass_(claim)
        else:
            self.fail(
                claim,
                expected="a 200 through the tunnel",
                actual="curl did not get a 200",
            )
            self.uplink_diag(port)

    def uplink_diag(self, port: int) -> None:
        host = re.sub(r"^[a-z]*://", "", self.tunnel_url)
        host = re.split(r"[:/]", host, maxsplit=1)[0]
        literal = "no" if (not host or re.search(r"[^0-9.]", host)) else "yes"
        report = self.dumpsys()
        egress = ""
        for line in report.splitlines():
            match = re.match(r"^ *egress {6}(.*)$", line)
            if match is not None:
                egress = match.group(1)
                break
        counters = ""
        for line in report.splitlines():
            match = re.match(r"^ *running *(.*)$", line)
            if match is not None and f"port {port}" in line:
                counters = match.group(1)
                break
        if not egress or egress.startswith("none"):
            iface = ""
        elif " on " in egress:
            iface = egress.rsplit(" on ", 1)[1].split()[0]
        else:
            iface = egress.split()[0] if " " in egress else ""
        ip = self._ping("1.1.1.1")
        reach = self._ping(host)
        if iface:
            egress_ip = self._ping("-I", iface, "1.1.1.1")
        else:
            egress_ip = "none"
        if egress_ip == "none":
            if "waiting" in egress:
                verdict = (
                    "the app is still waiting for a cellular network, so the "
                    "phone had none to give it"
                )
            else:
                verdict = (
                    "the app holds no cellular egress, so the proxy had nowhere "
                    "to send the request"
                )
        elif egress_ip == "no":
            verdict = (
                f"the app's egress ({iface}) cannot reach 1.1.1.1: the proxy was "
                "given a request that network could not carry"
            )
        elif ip == "no":
            verdict = (
                f"the app's egress ({iface}) reaches the internet while the "
                "phone's default route does not: the proxy was fine"
            )
        elif reach == "no" and literal == "yes":
            verdict = (
                f"the app's egress ({iface}) reaches the internet, but that "
                "address does not answer it: the check's own address was unreachable"
            )
        elif reach == "no":
            verdict = (
                f"the app's egress ({iface}) reaches the internet but {host} "
                "does not answer: the check's own name was the suspect"
            )
        else:
            verdict = (
                f"the app's egress ({iface}) and the phone's route both work, "
                "so the proxy is the suspect"
            )
        print(
            f"  uplink: the app reports its egress: {egress or 'none in the dump'}",
            file=self.out,
        )
        print(f"  uplink: {verdict}", file=self.out)
        if counters:
            print(f"  uplink: the app reports: {counters}", file=self.out)
        log_lines = [
            line
            for line in self.logcat("-d", "-s", "phone-link-proxy:V").splitlines()
            if f"port {port}" in line
        ][-20:]
        log_line = ""
        for line in log_lines:
            if re.search(
                r"refus|fail|error|timeout|unreachable|denied", line, re.IGNORECASE
            ):
                log_line = line
        if not log_line and log_lines:
            log_line = log_lines[-1]
        if log_line:
            print(
                "  uplink: the app says: "
                + re.sub(r".*phone-link-proxy: ", "", log_line),
                file=self.out,
            )
        evidence.append_uplink(
            self.paths.uplink,
            self.now_ms(),
            port,
            ip,
            reach,
            egress or "none",
            verdict,
        )

    def _ping(self, *args) -> str:
        result = self._local(
            ["adb", "-s", self.serial, "shell", " ".join(str(a) for a in ["ping", "-c", "1", "-W", "3", *args])],
            timeout=15,
        )
        said = result.stdout + result.stderr
        if " 1 received" in said:
            return "yes"
        if " 0 received" in said:
            return "no"
        return "unknown"

    # -- the run and its cleanup ---------------------------------------

    def run(self) -> None:
        selected = wanted_steps(self.only)
        for item in selected:
            self.steps_run += 1
            # Every step names itself before its checks run. The call also
            # flushes the previous step, so a step's timing and failure rows
            # land at its boundary; a filtered run's preamble keeps its own
            # name for its own row, and the next step names itself after it.
            self.step(item.name)
            item.run(self)
            if self.only and item.name == "install":
                preamble(self)
        self.finished = True

    def cleanup(self) -> int:
        """Put the phone back, finish the evidence, and return the exit status."""
        if self._cleaned or not self.evidence_open or self.phone is None:
            return 0 if self.failed == 0 else 1
        self._cleaned = True
        phone = self.phone
        self.stop_capture()
        self.stop_eta()
        # Which profiles are there has to be read before the service is stopped:
        # the dump is empty afterwards, and a guard that reads nothing deletes
        # nothing. Two spaces after the name: the help text above the facts also
        # has a line starting with "saved,".
        saved = self.saved_lines()
        phone.capture_stop()
        phone.phone("uninstall", self.capture_pkg)
        phone.phone("uninstall", self.devicetest_pkg)
        phone.restore_autofill()
        phone.restore_play_protect()
        self.stop_service()
        self.shell("cmd", "statusbar", "collapse")
        for leftover in HARNESS_PROFILES:
            if f'"{leftover}"' not in saved:
                continue
            self.shell(
                "am", "start-foreground-service", "-n", self.service,
                "-a", "org.phonelink.proxy.action.DELETE_PROFILE",
                "--es", "profile", leftover,
            )
        self.sleep(1)
        # The screen dumps the run made. uiautomator writes them on the card and
        # nothing removed them, so they outlived the run that asked for them.
        dumps = []
        for dump in ("/sdcard/proxy-app-ui.xml", "/sdcard/proxy-app-shot.xml"):
            self.shell("rm", "-f", dump)
            if self.shell_result("ls", dump).code == 0:
                dumps.append(dump)
        self.expect(
            "the run leaves no screen dumps on the phone's card",
            True,
            not dumps,
            actual_detail="still there: " + " ".join(dumps) if dumps else None,
        )
        # The instance the phone lives on: compared whole rather than field by
        # field, because a field that nobody thought to compare is exactly what
        # a shared store would change. Its live counters and uptime stamps are
        # normalized away first: the laptop's own uplink is this proxy, so the
        # run's traffic moves them without touching anything structural.
        if self.stable_before:
            stable_after = self.dumpsys_service(self.stable_service)
            before = normalized_dump(self.stable_before)
            after = normalized_dump(stable_after)
            if before == after:
                self.expect("the daily proxy is untouched", True, True)
            else:
                self.expect(
                    "the daily proxy is untouched",
                    True,
                    False,
                    actual_detail="the normalized dump differs (counters and timestamps ignored)",
                )
                diff = list(
                    difflib.unified_diff(
                        before.splitlines(),
                        after.splitlines(),
                        fromfile="before",
                        tofile="after",
                        lineterm="",
                    )
                )
                for line in diff[:12]:
                    print("  " + line, file=self.out)
        if phone.screen_timeout:
            self.shell(
                "settings", "put", "system", "screen_off_timeout",
                phone.screen_timeout,
            )
        if phone.unlocked:
            self.shell("input", "keyevent", "KEYCODE_SLEEP")
        if not self.keep_app:
            phone.phone("uninstall", self.pkg)
        self.flush_step()
        # A screenstream run that could not finalise or pull its file is a
        # failed run even when every step was green: there is nothing to look
        # at afterwards.
        if getattr(phone, "screenstream_failed", ""):
            self.fail(
                "the screenstream recording is finalised",
                expected="the provider's recording_file pulled to screen.mp4",
                actual=phone.screenstream_failed,
            )
        # Whether every instant the phone wrote down has a place in the recording.
        summary = getattr(phone, "clock_summary", "")
        if summary:
            self.expect(
                "the recording and the phone share a clock",
                True,
                True,
                note=f"({summary})",
            )
        elif getattr(phone, "clock_failed", False):
            self.fail(
                "the recording and the phone share a clock",
                expected="screenstream's recording_from_ns",
                actual=getattr(phone, "clock_error", "")
                or "screenstream's final reply gave no clock",
            )
        # The 0.4.0 pin writes a fragmented MP4: `ftyp` is followed by `moov`,
        # so a player can decode from byte 0. The claim needs both halves — the
        # file ffprobe can read, and the index before the media data.
        seconds = getattr(phone, "recording_seconds", None)
        if seconds is not None:
            recording = self.paths.artifacts / "screen.mp4"
            first_box = clock.first_box_after_ftyp(recording)
            plays = seconds > 0 and first_box == "moov"
            self.expect(
                "the recording plays from its first byte",
                True,
                plays,
                note=f"({seconds:.3f} s)" if plays else "",
                expected_detail=(
                    "ffprobe's duration and moov before the media data"
                ),
                actual_detail=(
                    f"{seconds:.3f} s, first box after ftyp is "
                    f"{first_box or 'none'}"
                ),
            )
        # A failed check brings the frames that explain it.
        if (
            self.paths.failures.exists()
            and len(self.paths.failures.read_text(encoding="utf-8").splitlines()) > 1
            and (self.paths.artifacts / evidence.CLOCK).exists()
        ):
            self._pictures()
        total = format(
            (self.now_ms() - self._run_start_ms()) / 1000.0, ".1f"
        )
        if self.partial:
            self.timing_row("PARTIAL", total, self.passed, self.failed, "partial")
        else:
            self.timing_row(
                "TOTAL",
                total,
                self.passed,
                self.failed,
                "ok" if self.failed == 0 else "failed",
            )
        if self.eta_planned > 0:
            taken_ms = int(float(total) * 1000)
            percent = (taken_ms - self.eta_planned) * 100.0 / self.eta_planned
            print(
                f"eta {eta.format_ms(taken_ms)} taken, "
                f"{eta.format_ms(self.eta_planned)} planned "
                f"({format(percent, '+.0f')}%)",
                file=self.out,
            )
        self.write_run_settings()
        print(f"timings: {self.paths.timings}", file=self.out)
        print(f"artifacts: {self.paths.artifacts}", file=self.out)
        print(f"\n{self.passed} passed, {self.failed} failed", file=self.out)
        if self.partial:
            print(
                f"partial run: {self.steps_run} of {len(STEPS)} steps "
                f"({self.only}); no TOTAL row in {self.paths.timings.name}",
                file=self.out,
            )
        return 0 if self.failed == 0 else 1

    def _pictures(self) -> None:
        log = self.paths.artifacts / "pictures.log"
        started = time.monotonic()
        try:
            done = subprocess.run(
                [sys.executable, str(self.pictures), str(self.paths.artifacts)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
                env=self.env,
            )
        except OSError as error:
            log.write_text(str(error) + "\n", encoding="utf-8")
            self.fail(
                "the failed checks bring their own pictures",
                expected="pictures.py to plan the failed checks' frames",
                actual=str(error),
            )
            return
        elapsed = time.monotonic() - started
        log.write_text(done.stderr, encoding="utf-8")
        if done.returncode == 0:
            frames = len([line for line in done.stdout.splitlines() if line])
            self.expect(
                "the failed checks bring their own pictures",
                True,
                True,
                note=f"({frames} frames, {elapsed:.2f} s)",
            )
        else:
            tail = done.stderr.splitlines()[-1] if done.stderr.splitlines() else ""
            self.fail(
                "the failed checks bring their own pictures",
                expected="pictures.py to plan the failed checks' frames",
                actual=tail or "pictures.py failed without a message",
            )
        budget = self.pictures_budget
        self.expect(
            "the pictures fit the post-processing budget",
            True,
            elapsed <= budget,
            note=f"({elapsed:.2f} s of {budget:g} s)",
            expected_detail=f"at most {budget:g} s in pictures.py",
            actual_detail=f"{elapsed:.2f} s in pictures.py",
        )

    def abort(self, status: int = 1) -> None:
        raise SystemExit(status)


def _base64_text(field: str) -> str:
    """One Base64URL field of ``state.txt``; ``~`` is the empty string."""
    if field == "~":
        return ""
    padded = field + "=" * (-len(field) % 4)
    try:
        return base64.urlsafe_b64decode(padded).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return ""


def _quote(value: str) -> str:
    return str(value).replace('"', '""')


def _show(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "nothing"
    return str(value)


def _signal_exit(signum, frame) -> None:
    raise SystemExit(130)
