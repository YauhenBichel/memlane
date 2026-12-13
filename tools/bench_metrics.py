#!/usr/bin/env python3
"""What recording metrics costs each command, on a made-up store (row 161; the budget is 5 ms).

    uv run python tools/bench_metrics.py              # 500 notes, 30 scopes, 15 rounds
    uv run python tools/bench_metrics.py --notes 1000 --rounds 30

Everything lives in a fresh temporary folder (HOME and the XDG folders point into it); nothing is
read from your own store, config or state. It prints timings only.

Two numbers per command:

- `parts`: the median time of what metrics add, measured directly: the per-tier counts a recall
  refresh makes for the record, the queue and folder gauges, and writing the line;
- `end to end`: the median of the whole command with metrics on, minus with them off. On a command
  that takes a second this difference is mostly noise, which is why `parts` is the figure to judge.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import statistics
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from bench_recall import Shape, make_store  # noqa: E402

from memlane import cli, config, metrics, recall  # noqa: E402
from memlane.config import Config  # noqa: E402

BUDGET_MS = 5.0
COMMANDS: tuple[tuple[str, list[str], str], ...] = (
    ("brief", ["brief"], ""),
    ("brief --hook", ["brief", "--hook"], "{}"),
    ("recall --refresh", ["recall", "--refresh"], ""),
    ("observe --mark --hook", ["observe", "--mark", "--hook"], '{"session_id": "bench"}'),
    ("observe --pending", ["observe", "--pending"], ""),
    ("doctor", ["doctor"], ""),
)


@contextlib.contextmanager
def _home() -> Iterator[Config]:
    saved = dict(os.environ)
    with tempfile.TemporaryDirectory(prefix="memlane-bench-") as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        os.environ.update(
            {
                "HOME": str(home),
                "XDG_CONFIG_HOME": str(home / ".config"),
                "XDG_STATE_HOME": str(home / ".local" / "state"),
                "XDG_CACHE_HOME": str(home / ".cache"),
            }
        )
        for key in ("MEMLANE_HOME", "MEMLANE_METRICS", "HARNESS_MEMORY_TIER_CHARS"):
            os.environ.pop(key, None)
        try:
            yield config.load()
        finally:
            os.environ.clear()
            os.environ.update(saved)


def _cli(argv: list[str], stdin: str) -> float:
    sys.stdin = io.StringIO(stdin)
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        start = time.perf_counter()
        cli.main(argv)
        return (time.perf_counter() - start) * 1000


def _median(fn: Callable[[], float], rounds: int) -> float:
    fn()  # warm: imports, the scan cache, the snapshots
    return statistics.median(fn() for _ in range(rounds))


def _timed_ms(fn: Callable[[], object]) -> float:
    start = time.perf_counter()
    fn()
    return (time.perf_counter() - start) * 1000


def _tier_counts_ms(cfg: Config, names: list[str] | None = None) -> float:
    """The tier counts a refresh of `names` (default: every scope) makes for the record."""
    paths = [cfg.recall_dir / f"{n}.json" for n in names] if names else sorted(cfg.recall_dir.glob("*.json"))
    datas = [json.loads(p.read_text(encoding="utf-8")) for p in paths]
    return _timed_ms(lambda: [recall.tier_counts(d, cfg.metrics.tier_chars) for d in datas])


def _write_ms(cfg: Config, label: str, argv: list[str], stdin: str) -> float:
    """Writing one line as big as the command's real one."""
    rows, _ = metrics.read(cfg)
    record = rows[-1] if rows else {"v": 1, "cmd": label}
    return _timed_ms(lambda: metrics.write(cfg.metrics_file, record, cfg.metrics.max_bytes))


def run(shape: Shape, rounds: int) -> list[tuple[str, float, float]]:
    out = []
    with _home() as cfg:
        make_store(cfg, shape)
        cli.main(["recall", "--refresh"])
        for label, argv, stdin in COMMANDS:
            os.environ["MEMLANE_METRICS"] = "0"
            off = _median(lambda a=argv, s=stdin: _cli(a, s), rounds)  # type: ignore[misc]
            os.environ.pop("MEMLANE_METRICS")
            on = _median(lambda a=argv, s=stdin: _cli(a, s), rounds)  # type: ignore[misc]
            parts = [_write_ms(cfg, label, argv, stdin) for _ in range(rounds)]
            if label in ("recall --refresh", "observe --pending", "observe --mark --hook", "doctor"):
                parts = [p + _timed_ms(lambda: metrics.gauges(cfg)) for p in parts]
            if label == "recall --refresh":
                parts = [p + _tier_counts_ms(cfg) for p in parts]
            if label.startswith("brief"):  # its refresh: global and the folder's project
                parts = [p + _tier_counts_ms(cfg, [recall.GLOBAL, "demo-00"]) for p in parts]
            out.append((label, statistics.median(parts), on - off))
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    p.add_argument("--notes", type=int, default=Shape.notes)
    p.add_argument("--scopes", type=int, default=Shape.scopes)
    p.add_argument("--rounds", type=int, default=15)
    args = p.parse_args(argv)
    shape = Shape(notes=args.notes, scopes=args.scopes)
    print(f"{shape.notes} notes, {shape.scopes} scopes, median of {args.rounds}; budget {BUDGET_MS} ms")
    print(f"{'command':<24} {'parts':>9} {'end to end':>11}")
    worst = 0.0
    for label, parts, diff in run(shape, args.rounds):
        worst = max(worst, parts)
        print(f"{label:<24} {parts:7.2f} ms {diff:8.2f} ms")
    print(f"worst parts: {worst:.2f} ms ({'within' if worst < BUDGET_MS else 'OVER'} the budget)")
    return 0 if worst < BUDGET_MS else 1


if __name__ == "__main__":
    raise SystemExit(main())
