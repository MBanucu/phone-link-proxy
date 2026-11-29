"""The planner is stdlib-only and the extractor re-exports its readers.

The planner is pure over the run folder and the extractor is the host ffmpeg
edge; neither may reach the phone. ``tests/pictures.test.sh`` imports
``pictures`` and calls ``read_sidecar``/``nearest_frame`` on it, and the
screenstream suite reads ``read_clock``/``video_seconds`` from the same module,
so the names are part of the import seam, not internal details.
"""

from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

from . import support
import pictures
import pictures_plan


def imported(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


class PicturesPlanTest(support.Case):
    def path(self, module) -> Path:
        return Path(module.__file__).resolve()

    def test_the_planner_imports_only_the_standard_library(self) -> None:
        names = imported(self.path(pictures_plan))
        self.same(
            sorted(
                name
                for name in names
                if name.split(".")[0] not in sys.stdlib_module_names
            ),
            [],
            "pictures_plan.py imports nothing outside the standard library",
        )

    def test_neither_module_reaches_the_phone_edge(self) -> None:
        for module in (pictures, pictures_plan):
            names = imported(self.path(module))
            self.same(
                sorted(
                    name
                    for name in names
                    if name.split(".")[0] in {"harness", "live", "phone"}
                ),
                [],
                f"{module.__name__}.py imports neither the phone edge nor the run",
            )

    def test_the_extractor_reexports_the_planners_readers(self) -> None:
        # pictures.read_sidecar/pictures.nearest_frame are called by the shell
        # suite, and read_clock/video_seconds by the screenstream suite; the
        # extractor must keep answering them after the split.
        for name in (
            "read_sidecar",
            "nearest_frame",
            "read_clock",
            "video_seconds",
            "read_failures",
            "plan",
            "by_failure",
        ):
            self.same(
                getattr(pictures, name),
                getattr(pictures_plan, name),
                f"pictures.{name} is the planner's",
            )


if __name__ == "__main__":
    unittest.main()
