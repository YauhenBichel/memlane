"""`memlane bench`: time the hot paths on a throwaway, made-up store.

It never touches your own store, config or state. Every run builds a fresh temporary folder,
writes a synthetic store there and runs `memlane` as a subprocess whose HOME, XDG folders and
MEMLANE_HOME all point into that folder; the variables that could point elsewhere (`MEMLANE_*`,
`HARNESS_*`, `LLM_HOPS_*`, `CLAUDE_CONFIG_DIR`) are dropped. The folder is removed afterwards.

The facts look like real ones: one long line each (about 1,500 characters on average, a few close
to 3 KB), with the code, paths and hashes real notes quote. The steps, in the order they run:

- `startup`: `memlane --version`, the interpreter and import cost every command pays;
- `refresh, cold`: the first `recall --refresh` (no scan cache, every fact scanned);
- `refresh, warm`: the same with nothing new;
- `refresh, one project`: `recall --refresh --scope <project>`;
- `brief, first`: `brief --cwd <project>` with no scan yet (scans global and the project);
- `brief, warm`: the SessionStart path on an unchanged store.

Times are wall-clock seconds of the whole subprocess, as a hook sees them.
"""

from __future__ import annotations

import json
import os
import platform
import random
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import __version__, paths, store

DROP_PREFIXES = ("MEMLANE_", "HARNESS_", "LLM_HOPS_", "XDG_", "CLAUDE_", "BASIC_MEMORY_")
KEEP = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "SYSTEMROOT", "TZ")
STEP_TIMEOUT = 600.0
PROJECT_DIR = "work"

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
    "Call `client.get(url, timeout=30)` then `raise_for_status()` before reading the body.",
    "Use `kubectl -n demo get pods` to check the rollout; never restart the shared gateway.",
)
TYPES = ("rule", "preference", "fact", "reference")


@dataclass(frozen=True)
class Shape:
    facts: int = 167
    projects: int = 4  # scopes besides global
    global_share: float = 0.6
    local_share: float = 0.05  # a few facts in memory-local/
    avg_chars: int = 1500
    long_share: float = 0.08  # facts of about 3 KB
    long_chars: int = 3000


@dataclass
class Step:
    name: str
    runs: list[float] = field(default_factory=list)

    @property
    def median(self) -> float:
        return statistics.median(self.runs) if self.runs else 0.0

    @property
    def best(self) -> float:
        return min(self.runs) if self.runs else 0.0


@dataclass
class Report:
    shape: Shape
    stored: dict[str, int]
    steps: list[Step]
    repeat: int

    def as_json(self) -> dict[str, Any]:
        return {
            "schema": "memlane-bench/1",
            "memlane": __version__,
            "python": platform.python_version(),
            "platform": f"{platform.system()} {platform.machine()}",
            "repeat": self.repeat,
            "shape": asdict(self.shape),
            "store": self.stored,
            "steps": [
                {
                    "step": s.name,
                    "median_s": round(s.median, 4),
                    "min_s": round(s.best, 4),
                    "runs_s": [round(r, 4) for r in s.runs],
                }
                for s in self.steps
            ],
        }


def _line(rng: random.Random, size: int) -> str:
    parts: list[str] = []
    used = 0
    while used < size:
        if rng.random() < 0.25:
            part = rng.choice(SNIPPETS)
        else:
            part = " ".join(rng.choice(WORDS) for _ in range(rng.randint(8, 24))).capitalize() + "."
        parts.append(part)
        used += len(part) + 1
    return " ".join(parts)[:size]


def _size(rng: random.Random, shape: Shape) -> int:
    if rng.random() < shape.long_share:
        return int(rng.uniform(0.9, 1.0) * shape.long_chars)
    return max(200, min(shape.long_chars, int(rng.gauss(shape.avg_chars * 0.92, shape.avg_chars / 3))))


def project_slugs(shape: Shape) -> list[str]:
    return [f"demo-{i}" for i in range(shape.projects)]


def make_store(root: Path, shape: Shape = Shape(), seed: int = 167) -> dict[str, int]:
    """Write a made-up store at `root`; returns counts (facts, chars, longest line)."""
    rng = random.Random(seed)  # noqa: S311 - made-up text, not a secret
    cloud, local = root / paths.PROJECT_CLOUD, root / paths.PROJECT_LOCAL
    for project in (cloud, local):
        store.create_project(project)
    slugs = project_slugs(shape)
    base = time.time() - 86400
    total = longest = 0
    for i in range(shape.facts):
        is_global = not slugs or rng.random() < shape.global_share
        is_local = rng.random() < shape.local_share
        slug = "" if is_global else slugs[i % len(slugs)]
        folder = (local if is_local else cloud) / ("global" if is_global else f"projects/{slug}")
        body = _line(rng, _size(rng, shape))
        meta = {
            "title": f"Fact {i}",
            "type": rng.choice(TYPES),
            "sensitivity": "local" if is_local else "cloud",
            "scope": "global" if is_global else f"project:{slug}",
        }
        if rng.random() < 0.1:
            meta["pin"] = "true"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"fact-{i:04d}.md"
        head = "".join(f"{k}: {v}\n" for k, v in meta.items())
        path.write_text(f"---\n{head}---\n{body}\n", encoding="utf-8")
        os.utime(path, (base + i, base + i))
        total += len(body)
        longest = max(longest, len(body))
    return {
        "facts": shape.facts,
        "avg_chars": round(total / shape.facts) if shape.facts else 0,
        "max_line_chars": longest,
        "scopes": 1 + len(slugs),
    }


def bench_env(tmp: Path, parent: Mapping[str, str] | None = None) -> dict[str, str]:
    """The subprocess environment: only harmless variables of `parent`, every memlane path in `tmp`."""
    parent = os.environ if parent is None else parent
    env = {k: v for k, v in parent.items() if k in KEEP and not k.startswith(DROP_PREFIXES)}
    home = tmp / "home"
    env.update(
        {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_STATE_HOME": str(home / ".local" / "state"),
            "XDG_CACHE_HOME": str(home / ".cache"),
            "MEMLANE_HOME": str(tmp / "store"),
            "PYTHONPATH": str(Path(__file__).resolve().parent.parent),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    return env


def _run(args: list[str], env: dict[str, str], cwd: Path) -> float:
    start = time.perf_counter()
    done = subprocess.run(
        [sys.executable, "-m", "memlane", *args],
        env=env,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=STEP_TIMEOUT,
        check=False,
    )
    took = time.perf_counter() - start
    if done.returncode != 0:
        tail = done.stderr.decode("utf-8", "replace").strip().splitlines()[-3:]
        raise RuntimeError(f"`memlane {' '.join(args)}` exited {done.returncode}: " + " / ".join(tail))
    return took


STEPS = (
    "startup",
    "refresh, cold",
    "refresh, warm",
    "refresh, one project",
    "brief, first",
    "brief, warm",
)


def run_once(tmp: Path, shape: Shape) -> tuple[dict[str, float], dict[str, int]]:
    """One full sequence in `tmp` (which must be empty and throwaway)."""
    env = bench_env(tmp)
    home = Path(env["HOME"])
    paths.make_private_dir(home)
    stored = make_store(Path(env["MEMLANE_HOME"]), shape)
    slug = project_slugs(shape)[0] if shape.projects else ""
    work = tmp / PROJECT_DIR / (slug or "no-project")
    (work / ".git").mkdir(parents=True)  # a git root named like the project: its scope is project:<slug>
    times = {
        "startup": _run(["--version"], env, tmp),
        "refresh, cold": _run(["recall", "--refresh"], env, tmp),
        "refresh, warm": _run(["recall", "--refresh"], env, tmp),
        "refresh, one project": _run(["recall", "--refresh", "--scope", slug or "global"], env, tmp),
        "brief, first": _run(["brief", "--cwd", str(work)], env, tmp),
        "brief, warm": _run(["brief", "--cwd", str(work)], env, tmp),
    }
    return times, stored


def run(shape: Shape = Shape(), repeat: int = 3) -> Report:
    steps = [Step(name) for name in STEPS]
    stored: dict[str, int] = {}
    for _ in range(max(1, repeat)):
        with tempfile.TemporaryDirectory(prefix="memlane-bench-") as name:
            times, stored = run_once(Path(name).resolve(), shape)
        for step in steps:
            step.runs.append(times[step.name])
    return Report(shape=shape, stored=stored, steps=steps, repeat=max(1, repeat))


def render(report: Report) -> str:
    s = report.stored
    head = (
        f"memlane {__version__} bench, synthetic store: {s.get('facts', 0)} facts, "
        f"{s.get('scopes', 0)} scopes, {s.get('avg_chars', 0)} chars average, "
        f"longest line {s.get('max_line_chars', 0)}; {report.repeat} run(s), wall-clock seconds\n"
    )
    width = max(len(step.name) for step in report.steps)
    lines = [head, f"{'step':<{width}}  {'median':>8}  {'min':>8}\n"]
    for step in report.steps:
        lines.append(f"{step.name:<{width}}  {step.median:8.3f}  {step.best:8.3f}\n")
    return "".join(lines)


def main(facts: int, repeat: int, fmt: str) -> int:
    if facts < 1 or repeat < 1:
        print("memlane bench: --facts and --repeat must be at least 1", file=sys.stderr)
        return 2
    try:
        report = run(Shape(facts=facts), repeat)
    except (RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"memlane bench: {exc}", file=sys.stderr)
        return 1
    if fmt == "json":
        print(json.dumps(report.as_json(), sort_keys=True))
    else:
        print(render(report), end="")
    return 0
