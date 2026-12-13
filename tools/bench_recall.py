#!/usr/bin/env python3
"""Time `memlane recall --refresh` on a made-up store at real-store scale (row 160).

    uv run python tools/bench_recall.py                     # 500 notes, 30 scopes, 170 global
    uv run python tools/bench_recall.py --notes 1000 --profile

Everything lives in a fresh temporary folder (HOME and the XDG folders point into it); nothing is
read from your own store, config or state. The notes are generated: random words, a few KB each,
with the code, paths and hashes real notes quote. It prints timings only.

Steps timed, in the order they run on a real machine:

- `full, cold`: the first full refresh (no scan cache yet);
- `full, warm`: the next full refresh with nothing changed;
- `brief path`: what the SessionStart hook adds (global and one project);
- `full, one fact changed`: a full refresh after one global fact was edited.
"""

from __future__ import annotations

import argparse
import cProfile
import os
import pstats
import random
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from memlane import config, recall, store  # noqa: E402
from memlane.config import Config  # noqa: E402
from memlane.scan import Scanner  # noqa: E402

WORDS = (
    "the build uses a cache for every request and the gateway keeps one model warm while the "
    "queue drains so retries back off after three attempts and the deploy script checks health "
    "before it moves traffic owner prefers small pull requests with tests tracing spans carry "
    "the route decision a snapshot holds three tiers local facts stay on the box config lives "
    "in toml files timeouts are thirty seconds logs rotate daily metrics go to the dashboard"
).split()
SNIPPETS = (
    "Run `uv run pytest -q` before pushing; CI runs ruff and mypy too.",
    "The service listens on 127.0.0.1:8080 and the docs live at https://example.com/docs.",
    "Fixed in commit 3f9c2a1b7d4e5f60718293a4b5c6d7e8f9012345 after the timeout regression.",
    "Config: /Users/you/projects/demo/config.toml, state in ~/.local/state/demo.",
    "```python\nresult = client.get(url, timeout=30)\nresult.raise_for_status()\n```",
    "Use `kubectl -n demo get pods` to check the rollout; never restart the shared gateway.",
)
TYPES = ("rule", "preference", "fact", "reference")


@dataclass(frozen=True)
class Shape:
    notes: int = 500
    scopes: int = 30  # global plus scopes - 1 projects
    global_facts: int = 170
    local_share: float = 0.05  # a few facts in memory-local/
    flagged: int = 3  # cloud facts the scan holds back
    note_bytes: int = 3000


def _body(rng: random.Random, size: int) -> str:
    lines: list[str] = []
    used = 0
    while used < size:
        if rng.random() < 0.25:
            line = rng.choice(SNIPPETS)
        else:
            line = " ".join(rng.choice(WORDS) for _ in range(rng.randint(8, 24))).capitalize() + "."
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


def _note(folder: Path, name: str, body: str, meta: dict[str, str], mtime: float) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    head = "".join(f"{k}: {v}\n" for k, v in meta.items())
    path = folder / f"{name}.md"
    path.write_text(f"---\n{head}---\n{body}\n", encoding="utf-8")
    os.utime(path, (mtime, mtime))


# Made-up secret shapes (assembled at run time so this file holds none): a scan hit each.
def _flagged_line(i: int) -> str:
    return "token: " + "gh" + "p_" + ("A1b2C3d4E5" * 4)[: 36 - i]


def make_store(cfg: Config, shape: Shape = Shape(), seed: int = 160) -> list[str]:
    """Write a made-up store; returns the project slugs."""
    rng = random.Random(seed)  # noqa: S311 - made-up text, not a secret
    for project in (cfg.cloud_project, cfg.local_project):
        store.create_project(project)
    slugs = [f"demo-{i:02d}" for i in range(shape.scopes - 1)]
    base = time.time() - 86400
    flagged = 0
    for i in range(shape.notes):
        is_global = i < shape.global_facts
        local = rng.random() < shape.local_share
        project = cfg.local_project if local else cfg.cloud_project
        slug = "" if is_global else slugs[i % len(slugs)]
        folder = project / ("global" if is_global else f"projects/{slug}")
        size = max(200, int(rng.gauss(shape.note_bytes, shape.note_bytes / 3)))
        body = _body(rng, size)
        if not local and flagged < shape.flagged and i % 50 == 7:
            body += "\n" + _flagged_line(flagged)
            flagged += 1
        meta = {
            "title": f"Note {i}",
            "type": rng.choice(TYPES),
            "sensitivity": "local" if local else "cloud",
            "scope": "global" if is_global else f"project:{slug}",
        }
        if rng.random() < 0.1:
            meta["pin"] = "true"
        if rng.random() < 0.3:
            meta["reviewed"] = "2026-12-01"
        _note(folder, f"note-{i:04d}", body, meta, base + i)
    return slugs


def _timed(fn: Callable[[], object]) -> float:
    start = time.perf_counter()
    fn()
    return time.perf_counter() - start


def run(shape: Shape, profile: bool = False) -> dict[str, float]:
    with tempfile.TemporaryDirectory(prefix="memlane-bench-") as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        env = {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_STATE_HOME": str(home / ".local" / "state"),
            "XDG_CACHE_HOME": str(home / ".cache"),
        }
        cfg = config.load(env)
        slugs = make_store(cfg, shape)
        scanner = Scanner(cfg.extra_rules, cfg.detect_secrets)
        times: dict[str, float] = {}
        prof = cProfile.Profile() if profile else None
        if prof:
            prof.enable()
        times["full, cold"] = _timed(lambda: recall.refresh(cfg, scanner))
        if prof:
            prof.disable()
        times["full, warm"] = _timed(lambda: recall.refresh(cfg, scanner))
        times["brief path"] = _timed(lambda: recall.refresh(cfg, scanner, [recall.GLOBAL, slugs[0]]))
        edited = next((cfg.cloud_project / "global").glob("*.md"))
        edited.write_text(edited.read_text(encoding="utf-8") + "One more line.\n", encoding="utf-8")
        times["full, one fact changed"] = _timed(lambda: recall.refresh(cfg, scanner))
        if prof:
            pstats.Stats(prof).sort_stats("cumulative").print_stats(25)
        return times


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    p.add_argument("--notes", type=int, default=Shape.notes)
    p.add_argument("--scopes", type=int, default=Shape.scopes)
    p.add_argument("--global-facts", type=int, default=Shape.global_facts)
    p.add_argument("--note-bytes", type=int, default=Shape.note_bytes)
    p.add_argument("--profile", action="store_true", help="cProfile the cold full refresh")
    args = p.parse_args(argv)
    shape = Shape(
        notes=args.notes, scopes=args.scopes, global_facts=args.global_facts, note_bytes=args.note_bytes
    )
    print(f"{shape.notes} notes, {shape.scopes} scopes, {shape.global_facts} global, ~{shape.note_bytes} B")
    for step, seconds in run(shape, args.profile).items():
        print(f"{step:<24} {seconds:8.3f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
