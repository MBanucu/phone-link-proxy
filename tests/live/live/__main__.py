"""The live driver's command line, and the phone-free modes.

    python3 -m live                 # a full run; needs a phone and the test APK
    python3 -m live --list          # the steps, in run order; no phone
    python3 -m live --plan          # the estimate for this selection; no phone
    PHONE_LIVE_ONLY='card toggle' python3 -m live

``--list`` and ``--plan`` exist so the step table and the estimate can be
compared with the shell harness without a phone: they never construct a
``Phone`` and never run adb. The live path is ``Driver.prepare`` + ``run`` +
``cleanup``, which is the same order the shell used (and cleanup runs even when
a step aborts).
"""

from __future__ import annotations

import os
import signal
import sys
from pathlib import Path

from .plan import (
    Paths,
    SelectionError,
    build_plan,
    normalize_only,
    unmet_preconditions,
    utc_run_id,
    wanted_steps,
)
from .runner import Driver, _signal_exit
from .steps import STEPS


def usage(program: str) -> str:
    return (
        f"usage: {program} [--list] [--plan] [--only <step>[,<step>...]]\n"
        "  a step name is the name the log prints; PHONE_LIVE_ONLY is the\n"
        "  same selection when no --only is given\n"
        "  --list  print the steps and exit (no phone)\n"
        "  --plan  print the estimate for this selection and exit (no phone)"
    )


def print_selection_error(only: str, out=sys.stderr) -> None:
    print(f'no step is called one of "{only}"; the steps are:', file=out)
    for item in STEPS:
        print(f"  {item.name}", file=out)


def print_precondition_error(
    unmet: list[tuple[str, str]], out=sys.stderr
) -> None:
    print("the selection leaves out a step it depends on:", file=out)
    for name, need in unmet:
        print(f'  "{name}" needs "{need}"', file=out)
    print("ask for both in the same selection, for example:", file=out)
    for name, need in unmet:
        print(f'  --only "{need},{name}"', file=out)


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    program = Path(sys.argv[0]).name
    only: str | None = None
    listing = False
    planning = False
    while arguments:
        argument = arguments.pop(0)
        if argument in ("-h", "--help"):
            print(usage(program))
            return 0
        if argument == "--list":
            listing = True
            continue
        if argument == "--plan":
            planning = True
            continue
        if argument == "--only":
            if not arguments:
                print(usage(program), file=sys.stderr)
                return 2
            only = arguments.pop(0)
            continue
        print(usage(program), file=sys.stderr)
        return 2

    env = dict(os.environ)
    selected = normalize_only(
        only if only is not None else env.get("PHONE_LIVE_ONLY", "")
    )

    if listing:
        for item in STEPS:
            print(item.name)
        return 0

    try:
        selected_steps = wanted_steps(selected)
    except SelectionError:
        print_selection_error(selected)
        return 2
    unmet = unmet_preconditions(selected_steps)
    if unmet:
        print_precondition_error(unmet)
        return 2

    if planning:
        root = Path(__file__).resolve().parents[3]
        run_id = utc_run_id()
        paths = Paths.from_env(env, root, run_id, selected)
        _, _, plan = build_plan(paths, selected, env)
        if selected:
            print(f"a partial run: only {selected}, and the preamble every step assumes")
        print(plan.text, end="")
        return 0

    driver = Driver(env=env, only=selected)
    code = 0
    try:
        signal.signal(signal.SIGTERM, _signal_exit)
    except (ValueError, OSError):
        pass
    try:
        driver.prepare()
        driver.run()
        driver.finished = True
    except KeyboardInterrupt:
        code = 130
    except SystemExit as error:
        code = int(error.code or 0)
    except Exception as error:  # a harness bug must still clean up
        print(f"harness error: {error}", file=sys.stderr)
        code = 1
    finally:
        verdict = driver.cleanup()
    if driver.finished:
        return verdict
    return code if code else verdict


if __name__ == "__main__":
    raise SystemExit(main())
