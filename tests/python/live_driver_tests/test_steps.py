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
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from ..live_harness_tests import support
from live import __main__ as entry
from live import plan, steps
from live.plan import (
    SelectionError,
    eta_order,
    unmet_preconditions,
    wanted_steps,
)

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

    def test_a_declared_precondition_is_an_earlier_step(self) -> None:
        names = [item.name for item in steps.STEPS]
        for item in steps.STEPS:
            for need in item.needs:
                self.same(
                    need in names,
                    True,
                    f"`{item.name}` names a real step as its precondition",
                )
                self.same(
                    names.index(need) < names.index(item.name),
                    True,
                    f"`{item.name}` needs `{need}`, which runs before it",
                )

    def test_header_warning_declares_auto_start_and_card_toggle_does_not(
        self,
    ) -> None:
        warning = next(item for item in steps.STEPS if item.name == "header warning")
        card = next(item for item in steps.STEPS if item.name == "card toggle")
        self.same(
            warning.needs,
            ("auto start",),
            "the mark needs the state the auto start step saves",
        )
        self.same(card.needs, (), "card toggle starts and stops its own proxy")


class PreconditionTest(support.Case):
    def test_a_selection_without_the_state_is_named(self) -> None:
        self.same(
            unmet_preconditions(wanted_steps("header warning")),
            [("header warning", "auto start")],
            "the missing step is named",
        )

    def test_a_selection_with_the_precondition_is_complete(self) -> None:
        self.same(
            unmet_preconditions(wanted_steps("auto start,header warning")),
            [],
            "asking for both leaves no gap",
        )
        self.same(
            unmet_preconditions(wanted_steps("card toggle")),
            [],
            "a self-contained step has no gap",
        )

    def test_the_error_names_both_steps(self) -> None:
        stream = io.StringIO()
        entry.print_precondition_error(
            [("header warning", "auto start")], stream
        )
        output = stream.getvalue()
        self.contains(
            output,
            '"header warning" needs "auto start"',
            "the error names the step and the state it does not set",
        )
        self.contains(
            output,
            '--only "auto start,header warning"',
            "and says how to ask for both",
        )

    def test_only_fails_fast_and_never_constructs_a_phone(self) -> None:
        with mock.patch.object(entry, "print_precondition_error") as printed:
            with mock.patch(
                "live.runner.Phone", side_effect=AssertionError("phone")
            ):
                code = entry.main(["--only", "header warning"])
        self.same(code, 2, "a selection without its precondition is refused")
        self.same(
            printed.call_args.args[0],
            [("header warning", "auto start")],
            "the refused selection names the missing step",
        )

    def test_the_environment_selection_has_the_same_guard(self) -> None:
        with mock.patch.dict(
            os.environ, {"PHONE_LIVE_ONLY": "header warning"}, clear=False
        ):
            with mock.patch.object(entry, "print_precondition_error") as printed:
                code = entry.main([])
        self.same(code, 2, "PHONE_LIVE_ONLY is guarded like --only")
        self.same(
            printed.call_args.args[0],
            [("header warning", "auto start")],
            "and names the same missing step",
        )

    def test_plan_refuses_the_gap_before_reading_history(self) -> None:
        with mock.patch.object(entry, "print_precondition_error") as printed:
            code = entry.main(["--plan", "--only", "header warning"])
        self.same(code, 2, "--plan refuses an impossible selection too")
        self.same(
            printed.call_args.args[0],
            [("header warning", "auto start")],
            "the plan error names the dependency",
        )

    def test_plan_accepts_the_selection_with_its_precondition(self) -> None:
        timings = self.sandbox.write(
            "result-live/timings.csv",
            "run,step,seconds,passed,failed,status\n",
        )
        with mock.patch.dict(
            os.environ, {"PHONE_LIVE_TIMINGS": str(timings)}, clear=False
        ):
            output = captured(
                entry.main, ["--plan", "--only", "auto start,header warning"]
            )
        self.contains(output, "plan ", "the plan is printed")
        self.contains(
            output,
            "a partial run: only auto start,header warning",
            "the run says it is partial",
        )
        self.contains(output, "auto start", "the precondition is priced")
        self.contains(output, "header warning", "and so is the step asked for")


class PlanIsPhoneFreeTest(support.Case):
    def test_plan_imports_neither_the_phone_nor_the_driver(self) -> None:
        source = Path(plan.__file__).resolve()
        tree = ast.parse(source.read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        self.same(
            sorted(
                name
                for name in imported
                if "phone" in name.split(".") or "runner" in name.split(".")
            ),
            [],
            "plan.py imports neither harness.phone nor the driver",
        )

    def test_the_plan_constructs_with_the_phone_poisoned(self) -> None:
        # An import of harness.phone under this poison raises, so a clean exit
        # proves the selection and the plan never needed the phone edge; the
        # live.runner check proves the driver was not imported either.
        script = (
            "import sys\n"
            "sys.modules['harness.phone'] = None\n"
            "import tempfile\n"
            "from pathlib import Path\n"
            "import live.plan as plan\n"
            "assert 'live.runner' not in sys.modules\n"
            "assert sys.modules.get('harness.phone') is None\n"
            "assert [item.name for item in plan.wanted_steps('stop')] == "
            "['unlock', 'install', 'stop']\n"
            "root = Path(tempfile.mkdtemp())\n"
            "(root / 'result-live').mkdir()\n"
            "(root / 'result-live' / 'timings.csv').write_text("
            "'run,step,seconds,passed,failed,status\\n', encoding='utf-8')\n"
            "paths = plan.Paths.from_env({}, root, 'r1', 'stop')\n"
            "order, estimate, printed = plan.build_plan(paths, 'stop', {})\n"
            "assert order == ['unlock', 'install', 'preamble', 'stop']\n"
            "assert printed.text\n"
            "print('ok')\n"
        )
        done = subprocess.run(
            [sys.executable, "-c", script],
            cwd=support.LIVE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        self.same(done.returncode, 0, done.stderr)
        self.same(done.stdout.strip(), "ok", "the phone-free plan ran")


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
