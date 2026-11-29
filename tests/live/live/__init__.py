"""The live step driver: ``tests/live/proxy-app.sh`` as a Python package.

The shell driver was one file with a step function per step, a claim list in
each, and a run folder whose CSVs are the record. This package keeps that shape:

* :mod:`live.steps` holds the steps in the order a full run takes them. Every
  step is a function named after itself and declares the claims it can print;
  ``PHONE_LIVE_ONLY`` selects among them by the same names the log prints.
* :mod:`live.verdicts` decides a claim: it prints ``PASS``/``FAIL``, appends
  the ``checks.csv`` row, records where a failure sits in the recording and
  prints the failure context.
* :mod:`live.plan` holds the paths, the step selection, the run order and the
  ETA plan — the phone-free half.
* :mod:`live.runner` holds the run: the evidence files, the ETA ticker, the
  phone edge and the cleanup that puts the phone back.
* :mod:`live.__main__` is the command line. ``--list`` and ``--plan`` are
  phone-free on purpose: they are how the step table and the estimate can be
  compared with the shell harness without a phone.

The source of truth for a claim is still the wording, not the file it lives in:
a filtered run and a full run print the same ``PASS``/``FAIL`` lines, and
``checks.csv`` keeps one row per verdict in the same eight columns.

``python3 -m live`` needs ``tests/live`` on ``PYTHONPATH`` (the flake and the
tests do that). ``tests/live/proxy-app.py`` is the same command for a shell.
"""

from __future__ import annotations

__all__ = ["plan", "runner", "steps", "verdicts"]
