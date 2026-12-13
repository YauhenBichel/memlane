"""The local metrics log: one JSON line per command in `<state>/metrics.jsonl` (row 161).

What a line holds, and nothing else (SECURITY.md lists every field):

- `v` (format 1), `ts` (UTC, ISO 8601), `memlane` (version), `cmd` (a fixed name such as `brief` or
  `observe.pending`), `hook` (true in hook mode), `ms` (duration), `exit` (exit status) and
  `status` (a short fixed word such as `ok`, `offline` or `exception`);
- `n`: counts, `refresh`: the recall refresh's counts, `scopes`: counts per scope, keyed by
  `global` or a scope slug.

Never a fact's text, a title, a note's path, a folder path from `scopes.toml`, a session id or a
secret. That is enforced here, not only by the callers: a key must be a short lower-case word, a
value a number, a scope key a valid slug, and `status` a short lower-case word, or it is dropped.

The file is 0600 in the 0700 state folder, opened without following a symlink. When a line would
take it past `[metrics] max_bytes` it becomes `metrics.jsonl.1` (the previous `.1` is dropped).
`[metrics] enabled = false` (or MEMLANE_METRICS=off) turns it off. Writing a line never fails the
command: any error is swallowed, and `memlane doctor` says when the file cannot be written.
"""

from __future__ import annotations

import json
import math
import os
import re
import stat
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import __version__, paths, recall
from .config import Config

FORMAT = 1
# Every command that records; anything else is never written.
COMMANDS = frozenset(
    {
        "brief",
        "recall.refresh",
        "observe.mark",
        "observe.pending",
        "review.propose",
        "review.show",
        "review.apply",
        "migrate.plan",
        "migrate.apply",
        "migrate.verify",
        "doctor",
    }
)
_KEY = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
_WORD = re.compile(r"^[a-z][a-z0-9-]{0,23}$")
MAX_SCOPES = 500  # per line; a store with more scopes records the first ones by name
MAX_KEYS = 64  # per counts object
REFRESH_KEYS = (
    "ms",
    "written",
    "unchanged",
    "removed",
    "errors",
    "held_back",
    "scanned",
    "cached",
    "flagged",
)


Number = int | float


def _number(value: Any) -> Number | None:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return round(value, 3)
    return None


def clean_counts(raw: Mapping[str, Any]) -> dict[str, Number]:
    """Only `short_word: number` pairs survive; anything else (text, paths, lists) is dropped."""
    out: dict[str, Number] = {}
    for key, value in raw.items():
        number = _number(value)
        if isinstance(key, str) and _KEY.match(key) and number is not None and len(out) < MAX_KEYS:
            out[key] = number
    return out


def clean_scopes(raw: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Number]]:
    out: dict[str, dict[str, Number]] = {}
    for name, counts in raw.items():
        if len(out) >= MAX_SCOPES:
            break
        if isinstance(name, str) and recall.valid_name(name) and isinstance(counts, Mapping):
            cleaned = clean_counts(counts)
            if cleaned:
                out[name] = cleaned
    return out


def clean_word(value: Any) -> str:
    return value if isinstance(value, str) and _WORD.match(value) else "other"


# --- one command's run -------------------------------------------------------------------------


@dataclass
class Run:
    cmd: str
    hook: bool = False
    started: float = field(default_factory=time.time)
    perf: float = field(default_factory=time.perf_counter)
    status: str = ""
    counts: dict[str, Any] = field(default_factory=dict)
    refresh: dict[str, Any] = field(default_factory=dict)
    scopes: dict[str, dict[str, Any]] = field(default_factory=dict)
    cfg: Config | None = None  # the config the command loaded; finish() writes with it

    def record(self, exit_code: int, now_perf: float | None = None) -> dict[str, Any]:
        """The line to write, cleaned: nothing but fixed names, slugs and numbers."""
        ms = ((time.perf_counter() if now_perf is None else now_perf) - self.perf) * 1000
        out: dict[str, Any] = {
            "v": FORMAT,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.started)),
            "memlane": __version__,
            "cmd": self.cmd if self.cmd in COMMANDS else "other",
            "ms": round(ms, 1),
            "exit": exit_code if isinstance(exit_code, int) and not isinstance(exit_code, bool) else -1,
            "status": clean_word(self.status or ("ok" if exit_code == 0 else "failed")),
        }
        if self.hook:
            out["hook"] = True
        counts = clean_counts(self.counts)
        if counts:
            out["n"] = counts
        refresh = clean_counts(self.refresh)
        if refresh:
            out["refresh"] = refresh
        scopes = clean_scopes(self.scopes)
        if scopes:
            out["scopes"] = scopes
        return out


# One process runs one command, so its run is kept here rather than passed through every call
# path that adds a count; `start` and `finish` bracket it in `cli.main`.
_current: Run | None = None


def start(cmd: str, hook: bool = False) -> Run:
    global _current  # code-gate: ignore[design/global-state] - one run per process, see above
    _current = Run(cmd, hook=hook)
    return _current


def current() -> Run | None:
    return _current


def count(**values: Any) -> None:
    """Add counts to this command's line (a no-op when nothing is recording)."""
    if _current is not None:
        _current.counts.update(values)


def set_status(word: str) -> None:
    if _current is not None:
        _current.status = word


def scope_counts(name: str, values: Mapping[str, Any]) -> None:
    if _current is not None:
        _current.scopes.setdefault(name, {}).update(values)


def note_refresh(result: recall.Refresh) -> None:
    """A recall refresh's counts; several refreshes in one command add up, and a scope refreshed twice
    keeps the newest counts (merged into what the command recorded for it, like `brief_facts`)."""
    if _current is None or result.status != "ok":
        return
    for key in REFRESH_KEYS:
        _current.refresh[key] = _current.refresh.get(key, 0) + getattr(result, key)
    for name, values in result.per_scope.items():
        _current.scopes.setdefault(name, {}).update(values)


def discard() -> None:
    global _current  # code-gate: ignore[design/global-state] - one run per process
    _current = None


# --- gauges: sizes of queues and folders, counts only -------------------------------------------


def _count_lines(path: Path) -> int:
    try:
        with path.open("rb") as fh:
            return sum(1 for line in fh if line.strip())
    except OSError:
        return 0


def _count_md(folder: Path) -> int:
    if not folder.is_dir():
        return 0
    return sum(1 for p in folder.rglob("*.md") if p.is_file() and not p.is_symlink())


def gauges(cfg: Config) -> dict[str, int]:
    """Inbox, review queue, observer queue and quarantine sizes. Reads names and line counts only."""
    from . import observe, review

    pending = observe.pending_dir(cfg)
    last = review.last_review(cfg)
    return {
        "inbox": _count_md(cfg.cloud_project / "inbox") + _count_md(cfg.local_project / "inbox"),
        "review_queue": _count_lines(observe.queue_file(cfg)),
        "review_open": max(last[1], 0) if last else 0,
        "observe_pending": sum(1 for p in pending.glob("*.json")) if pending.is_dir() else 0,
        "observe_skipped": _count_lines(observe.skipped_file(cfg)),
        "quarantined": _count_md(cfg.state_dir / "quarantine"),
    }


def note_gauges(cfg: Config) -> None:
    if _current is None or not cfg.metrics.enabled:
        return
    try:
        count(**gauges(cfg))
    except Exception:  # noqa: BLE001, S110 - a gauge is never worth failing the command
        pass


# --- writing -----------------------------------------------------------------------------------


def rotated(path: Path) -> Path:
    return path.with_name(path.name + ".1")


def write(path: Path, record: Mapping[str, Any], max_bytes: int) -> bool:
    """Append one line, 0600, no symlink followed; rotate first when it would pass `max_bytes`."""
    line = (json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")
    paths.make_private_dir(path.parent)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        st = None
    if st is not None and stat.S_ISREG(st.st_mode) and st.st_size + len(line) > max_bytes:
        os.replace(path, rotated(path))
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            return False
        if stat.S_IMODE(st.st_mode) != 0o600:
            os.fchmod(fd, 0o600)
        os.write(fd, line)
    finally:
        os.close(fd)
    return True


def finish(exit_code: int, cfg: Config | None = None) -> bool:
    """Write this command's line. Never raises: True when a line was written."""
    global _current  # code-gate: ignore[design/global-state] - one run per process
    run, _current = _current, None
    if run is None:
        return False
    try:
        if cfg is None:
            from . import config

            cfg = config.load()
        if not cfg.metrics.enabled:
            return False
        return write(cfg.metrics_file, run.record(exit_code), cfg.metrics.max_bytes)
    except Exception:  # noqa: BLE001 - metrics never fail a command
        return False


# --- reading -----------------------------------------------------------------------------------


MAX_READ = 200_000_000


def read(cfg: Config) -> tuple[list[dict[str, Any]], int]:
    """Every format-1 line in `metrics.jsonl.1` and `metrics.jsonl`, oldest first, and how many lines
    could not be read."""
    rows: list[dict[str, Any]] = []
    bad = 0
    for path in (rotated(cfg.metrics_file), cfg.metrics_file):
        for raw in _lines(path):
            try:
                row = json.loads(raw)
            except ValueError:
                bad += 1
                continue
            if isinstance(row, dict) and row.get("v") == FORMAT and isinstance(row.get("ts"), str):
                rows.append(row)
            else:
                bad += 1
    return rows, bad


def _lines(path: Path) -> Iterator[bytes]:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_READ:
            return
        with path.open("rb") as fh:
            for line in fh:
                if line.strip():
                    yield line
    except OSError:
        return


def problem(cfg: Config) -> str | None:
    """Why the metrics file cannot be written, or None. For doctor: it writes nothing."""
    path = cfg.metrics_file
    folder = path.parent
    try:
        if path.is_symlink():
            return f"{path} is a symlink; memlane will not write through it"
        if path.exists():
            if not path.is_file():
                return f"{path} is not a regular file"
            if not os.access(path, os.W_OK):
                return f"{path} is not writable"
        elif folder.exists() and not os.access(folder, os.W_OK | os.X_OK):
            return f"{folder} is not writable"
    except OSError as exc:
        return f"{path}: {type(exc).__name__}"
    return None
