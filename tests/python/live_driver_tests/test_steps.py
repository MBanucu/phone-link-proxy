"""The step table, the claims and the phone-free selection modes.

These are the parity checks that do not need a phone: the names and order are
the shell's, every step declares the claims it prints, and ``--list``/``--plan``
answer without constructing a ``Phone``.
"""

from __future__ import annotations

import ast
import contextlib
import io
import os
import unittest
from pathlib import Path
from unittest import mock

from ..live_harness_tests import support
from live import __main__ as entry
from live import steps
from live.runner import SelectionError, eta_order, wanted_steps

# The shell's STEPS array at tests/live/proxy-app.sh:2268, kept verbatim.
SHELL_STEPS = (
    "unlock",
    "install",
    "panel",
    "auto start",
    "header warning",
    "panel state",
    "allowed network",
    "anonymous from the panel",
    "unrelated SSID",
    "predicate bypass",
    "profiles over adb",
    "plain Save",
    "save as",
    "card toggle",
    "rename",
    "info marks",
    "all events",
    "new proxy",
    "ten proxies",
    "several at once",
    "deleting a proxy while it runs",
    "the page from the inside",
    "proxy log",
    "stop",
    "tile",
)

CLAIM_CALLS = {"expect", "contains", "prefix", "pass_", "fail", "tunnel_check"}


def captured(function, *args, **kwargs) -> str:
    stream = io.StringIO()
    with contextlib.redirect_stdout(stream):
        result = function(*args, **kwargs)
    if isinstance(result, int):
        return stream.getvalue()
    return stream.getvalue()


class StepTableTest(support.Case):
    def test_the_order_and_spelling_are_the_shells(self) -> None:
        self.same(steps.STEP_NAMES, SHELL_STEPS, "the steps are the shell's order")

    def test_every_name_is_unique(self) -> None:
        self.same(
            len(set(steps.STEP_NAMES)),
            len(steps.STEP_NAMES),
            "a step name is unique, because PHONE_LIVE_ONLY matches it",
        )

    def test_every_step_declares_the_claims_it_prints(self) -> None:
        source = Path(steps.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        functions = {
            node.name: node
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
        }
        for item in steps.STEPS:
            function = functions[item.run.__name__]
            found: set[str] = set()
            for node in ast.walk(function):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in CLAIM_CALLS
                    and node.args
                ):
                    argument = node.args[0]
                    if isinstance(argument, ast.Constant) and isinstance(
                        argument.value, str
                    ):
                        found.add(argument.value)
            self.same(
                found,
                set(item.claims),
                f"`{item.name}` declares exactly the claims it prints",
            )

    def test_claims_are_not_shared_between_steps(self) -> None:
        owners: dict[str, list[str]] = {}
        for item in steps.STEPS:
            for claim in item.claims:
                owners.setdefault(claim, []).append(item.name)
        shared = {claim: names for claim, names in owners.items() if len(names) > 1}
        self.same(
            shared,
            {"the list is showing": ["ten proxies", "several at once"]},
            "only the shell's two list claims are shared, and on purpose",
        )

    def test_full_selection_is_every_step(self) -> None:
        self.same(
            [item.name for item in wanted_steps("")],
            list(SHELL_STEPS),
            "a full run asks for every step",
        )

    def test_filtered_selection_keeps_the_preamble(self) -> None:
        selected = wanted_steps("card toggle,rename")
        self.same(
            [item.name for item in selected],
            ["unlock", "install", "card toggle", "rename"],
            "a filtered run does unlock and install before the steps it asked for",
        )

    def test_an_unknown_step_is_refused(self) -> None:
        for only in ("card", "card toggle,,rename", "stop extra"):
            try:
                wanted_steps(only)
            except SelectionError:
                continue
            self.fail(f"`{only}` should not select a step")

    def test_spaces_around_a_step_name_are_the_shells(self) -> None:
        self.same(
            [item.name for item in wanted_steps(" card toggle , rename ")],
            ["unlock", "install", "card toggle", "rename"],
            "spaces around the names do not change the selection",
        )

    def test_eta_order_pays_for_the_preamble_only_when_filtered(self) -> None:
        full = eta_order("")
        self.same(
            "install" in full and "preamble" not in full,
            True,
            "a full run has no preamble to price",
        )
        filtered = eta_order("stop")
        self.same(
            filtered,
            ["unlock", "install", "preamble", "stop"],
            "a filtered plan prices the steps it asked for and its preamble",
        )


class PhoneFreeModeTest(support.Case):
    def test_list_prints_the_steps_and_constructs_no_phone(self) -> None:
        # --list is answered before any Driver or Phone exists; a stubbed Phone
        # that would fail loudly proves it.
        with mock.patch("live.runner.Phone", side_effect=AssertionError("phone")):
            output = captured(entry.main, ["--list"])
        self.same(output.splitlines(), list(SHELL_STEPS), "--list prints every step")

    def test_plan_reads_history_without_a_phone(self) -> None:
        timings = self.sandbox.write(
            "result-live/timings.csv",
            "run,step,seconds,passed,failed,status\n"
            "r1,stop,7.0,2,0,ok\n"
            "r1,TOTAL,7.0,2,0,ok\n",
        )
        environment = {
            "PHONE_LIVE_TIMINGS": str(timings),
            "PHONE_LIVE_ONLY": "stop",
            "PHONE_LIVE_ETA_RUNS": "5",
        }
        with mock.patch.dict(os.environ, environment, clear=False):
            with mock.patch(
                "live.runner.Phone", side_effect=AssertionError("phone")
            ):
                output = captured(entry.main, ["--plan"])
        self.contains(output, "a partial run: only stop", "the plan says it is partial")
        self.contains(output, "plan ", "the plan line is printed")
        self.contains(output, "stop", "the step it asked for is priced")
        self.contains(output, "preamble", "the preamble is priced too")

    def test_plan_for_a_full_run_prices_every_step(self) -> None:
        timings = self.sandbox.write(
            "result-live/timings.csv",
            "run,step,seconds,passed,failed,status\n"
            "r1,stop,7.0,2,0,ok\n"
            "r1,TOTAL,7.0,2,0,ok\n",
        )
        environment = {"PHONE_LIVE_TIMINGS": str(timings)}
        with mock.patch.dict(os.environ, environment, clear=False):
            os.environ.pop("PHONE_LIVE_ONLY", None)
            output = captured(entry.main, ["--plan"])
        self.contains(output, "stop", "a full plan names the step with history")
        self.contains(output, "unlock", "and the steps without one")
        self.same("a partial run" in output, False, "a full plan is not partial")


if __name__ == "__main__":
    unittest.main()
