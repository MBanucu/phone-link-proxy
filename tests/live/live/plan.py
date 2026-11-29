"""Step selection, evidence paths and the plan — with no phone.

``--list`` and ``--plan`` answer before a ``Driver`` or a ``Phone`` exists, so
this module is pure file and text work over :data:`live.steps.STEPS`: where a
run writes its evidence, which steps a selection names and the order the
estimate prices. It imports ``.steps``, ``harness.eta`` and ``harness.evidence``
and must never import ``harness.phone`` or the driver.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from harness import eta, evidence

from .steps import STEPS, Step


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
