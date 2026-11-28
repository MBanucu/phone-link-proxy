#!/usr/bin/env python3
"""The live harness entry point: ``tests/live/proxy-app.py``.

The package is ``tests/live/live``; this file is the executable spelling, so a
run is ``tests/live/proxy-app.py`` instead of ``python3 -m live`` from the
harness directory. ``--list`` and ``--plan`` need no phone.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from live.__main__ import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
