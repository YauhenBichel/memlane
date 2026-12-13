"""`memlane doctor`: where everything is, what the store holds, and what looks wrong.

It never prints a note's text, only paths, counts and rule ids. It does not call `bm`
unless asked (`--bm`), because each call takes about 4 seconds.
"""

from __future__ import annotations

import json
import sqlite3
import stat
from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path
from urllib.parse import urlsplit

from . import __version__, bm, metrics, model, observe, paths, privacy, recall, review, state, store
from .config import Config
from .scan import detect_secrets_available

Out = Callable[[str], None]


class Report:
    def __init__(self, out: Out = print) -> None:
        self.out = out
        self.problems = 0
        self.warnings = 0

    def ok(self, text: str) -> None:
        self.out(f"  ok    {text}")

    def info(self, text: str) -> None:
        self.out(f"  info  {text}")

    def warn(self, text: str) -> None:
        self.warnings += 1
        self.out(f"  warn  {text}")

    def problem(self, text: str) -> None:
        self.problems += 1
        self.out(f"  FAIL  {text}")


def _loose(path: Path) -> bool:
    try:
        return bool(stat.S_IMODE(path.stat().st_mode) & 0o077)
    except OSError:
        return False


def check_paths(cfg: Config, r: Report) -> None:
    r.out("paths")
    r.info(f"config {cfg.config_file}" + ("" if cfg.config_file.exists() else " (not written yet)"))
    r.info(f"state  {cfg.state_dir}")
    r.info(f"store  {cfg.store}")
    synced = paths.synced_folder(cfg.store)
    if synced:
        r.warn(f"the store is inside a {synced} folder: its notes leave this machine")
    for folder in (cfg.store, cfg.cloud_project, cfg.local_project, cfg.state_dir):
        if folder.exists() and _loose(folder):
            r.warn(f"{folder} can be read by other users (chmod 700 it)")


def _scope_of_path(project: Path, path: Path) -> str:
    parts = path.relative_to(project).parts
    if parts[0] == "global":
        return "global"
    if parts[0] in ("projects", "history") and len(parts) > 2:
        return f"project:{parts[1]}"
    return "?"


def check_project(project: Path, expected: str, r: Report) -> Counter[tuple[str, str]]:
    """The checks, and the notes per (folder scope, sensitivity)."""
    name = project.name
    counts: Counter[tuple[str, str]] = Counter()
    if not project.is_dir():
        r.warn(f"{name}: missing; run `memlane init`")
        return counts
    wrong_sensitivity = 0
    wrong_folder = 0
    for note in store.notes_in(project):
        folder_scope = _scope_of_path(project, note.path)
        counts[(folder_scope, note.sensitivity)] += 1
        if note.sensitivity != expected:
            wrong_sensitivity += 1
        if note.scope and note.scope != folder_scope:
            wrong_folder += 1
    total = sum(counts.values())
    r.ok(f"{name}: {total} notes, git {'yes' if (project / '.git').exists() else 'no'}")
    for (scope, sens), n in sorted(counts.items()):
        r.info(f"{name}: {scope} {sens}: {n}")
    if wrong_sensitivity and expected == "cloud":
        r.warn(f"{name}: {wrong_sensitivity} note(s) are not `sensitivity: cloud` and are never briefed")
    if wrong_sensitivity and expected == "local":
        r.problem(f"{name}: {wrong_sensitivity} note(s) say `sensitivity: cloud` in the local project")
    if wrong_folder:
        r.warn(
            f"{name}: {wrong_folder} note(s) have a `scope` that disagrees with their folder; never briefed"
        )
    return counts


def check_state(cfg: Config, r: Report) -> None:
    r.out("state")
    last = state.load(cfg.state_dir).get("last_brief")
    if isinstance(last, dict):
        r.info(f"last brief: {last.get('facts')} facts, {last.get('chars')} chars, {last.get('scope')}")
    else:
        r.info("no briefing yet")
    qdir = cfg.state_dir / "quarantine"
    quarantined = sum(1 for p in qdir.rglob("*.md")) if qdir.is_dir() else 0
    if quarantined:
        r.warn(f"{quarantined} note(s) in {qdir}: look at them, then move them back or delete them")


def check_scan(cfg: Config, r: Report) -> None:
    r.out("scan")
    vendored = privacy.vendored_ruleset()
    r.ok(f"privacy rules v{vendored.get('source_version', '?')} ({len(vendored.get('rules', []))} rules)")
    if cfg.detect_secrets and not detect_secrets_available():
        r.warn("detect-secrets is not importable; only the built-in rules run")
    if cfg.llm_harness_rules:
        compare_harness_rules(Path(cfg.llm_harness_rules).expanduser(), vendored, r)


def compare_harness_rules(path: Path, vendored: dict[str, object], r: Report) -> None:
    try:
        theirs = privacy.privacy_rules_of(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        r.warn(f"cannot read llm-harness rules at {path}: {type(exc).__name__}")
        return
    if theirs == vendored.get("rules"):
        r.ok("privacy rules match llm-harness")
    else:
        r.warn("privacy rules differ from llm-harness's; update memlane or llm-harness")


def db_projects(db: Path) -> list[str] | None:
    """Project names in a Basic Memory database, read-only; None when it cannot be read.

    [unverified] the `project` table and its `name` column are what Basic Memory 1.1 uses
    (P0 read them); another version may differ, and then this check reports "cannot read".
    """
    if not db.is_file():
        return None
    try:
        con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=1)
        try:
            rows = con.execute("SELECT name FROM project").fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    return sorted(str(row[0]) for row in rows)


def check_bm_dirs(cfg: Config, r: Report, env: Mapping[str, str] | None = None) -> None:
    """Section 2.1: each config folder knows exactly its project; nothing lands in ~/."""
    for project in paths.PROJECTS:
        folder = bm.config_dir_for(cfg, project)
        if not folder.is_dir():
            continue
        problem = bm.check_config_dir(cfg, project)
        if problem:
            r.problem(f"{project}: {problem}")
        else:
            r.ok(f"{folder} knows only `{project}`")
        names = db_projects(folder / "memory.db")
        if names is None:
            continue
        others = [n for n in names if n not in (project, "main")]
        if others:
            r.problem(f"{folder.name}/memory.db holds {', '.join(others)}; run `memlane reindex --rebuild`")
    home = bm.home_dir(cfg)
    if home.is_dir() and any(p.suffix == ".md" for p in home.rglob("*")):
        r.warn(f"{home} (BASIC_MEMORY_HOME) holds notes; it should stay empty")
    user_home = paths.home(env)
    for name in ("basic-memory", ".basic-memory"):
        if (user_home / name).exists():
            r.warn(f"{user_home / name} exists; memlane never uses it (an older or separate Basic Memory?)")


def check_bm(cfg: Config, r: Report, call: bool, runner: bm.Runner = bm.run) -> None:
    r.out("basic memory (optional)")
    exe = bm.find_bm(cfg)
    if exe is None:
        r.info("not installed (memlane works without it)")
        return
    r.info(f"bm at {exe}; supported {bm.SUPPORTED_BM}; config {cfg.state_dir / 'bm'}; search {cfg.bm_search}")
    check_bm_dirs(cfg, r)
    if not call:
        r.info("run `memlane doctor --bm` to ask it for its version and index state (slow)")
        return
    ver = bm.version(exe, runner)
    if bm.supported(ver):
        r.ok(f"version {ver}")
    else:
        r.warn(f"version {ver or 'unknown'} is outside {bm.SUPPORTED_BM}")
    for project in paths.PROJECTS:
        if not bm.config_dir_for(cfg, project).is_dir():
            continue
        status = runner([exe, "status", "--json"], bm.env_for(cfg, project))
        if status.code != 0:
            r.warn(f"{project}: `bm status` failed (exit {status.code})")
        elif '"pending"' in status.out:
            r.info(f"{project}: files changed since the last index; `memlane reindex --project {project}`")


def check_observe(cfg: Config, r: Report) -> None:
    """The observer, without calling the model: what is pending, dropped, skipped, and why it is off."""
    r.out("observer")
    handoff = cfg.observe.handoff_dir
    mc = cfg.model
    if handoff is None or not handoff.is_dir():
        r.info(f"off: context-handoff not found (no {handoff})")
    if not mc.configured:
        r.info("off: no [model] in config.toml; `memlane init --model` finds one on this machine")
    else:
        refusal = model.check_url(mc.url, mc.trusted_remote)
        if refusal:
            r.problem(f"model refused: {refusal}")
        else:
            name = model.HARNESS_MODEL if mc.profile == "llm-harness" else mc.name
            remote = "" if model.loopback_host(urlsplit(mc.url).hostname or "") else ", trusted remote"
            r.ok(f"model {name} at {mc.url} ({mc.profile} profile{remote})")
    status = observe.load_status(cfg)
    pending = observe.markers(cfg)
    if pending:
        since = (
            f"; model unreachable since {status['unreachable_since']}"
            if status.get("unreachable_since")
            else ""
        )
        r.info(f"{len(pending)} session(s) pending{since}")
    if status.get("last_run"):
        message = f" ({status['last_message']})" if status.get("last_message") else ""
        line = f"last run {status['last_run']}: {status.get('last_status')}{message}"
        (r.info if status.get("last_status") in ("ok", "idle", "offline", "off") else r.warn)(line)
    if status.get("dropped"):
        r.warn(
            f"{status['dropped']} pending session(s) dropped (older than {cfg.observe.max_age_days} days"
            f" or beyond {cfg.observe.max_markers}), last on {status.get('last_dropped')}"
        )
    skipped = observe.read_jsonl(observe.skipped_file(cfg))
    if skipped:
        r.warn(f"{len(skipped)} session(s) skipped, never sent or never written; the last ones:")
        for row in skipped[-5:]:
            rules = f" {', '.join(map(str, row['rules']))}" if row.get("rules") else ""
            r.info(f"  {row.get('at')} session {row.get('session')}: {row.get('reason')}{rules}")
    queued = observe.read_jsonl(observe.queue_file(cfg))
    if queued:
        r.info(f"{len(queued)} fact proposal(s) in {observe.queue_file(cfg)} wait for review")
    last = review.last_review(cfg)
    if last is None:
        r.info("no review yet: `memlane review propose` (or `--no-model` to list candidates)")
    elif last[1] < 0:
        r.warn(f"review {last[0]} cannot be read")
    else:
        r.info(f"last review {last[0]}: {last[1]} proposal(s) still open")


def _check_snapshot(path: Path, r: Report) -> None:
    check = recall.check_file(path)
    for text in check.problems:
        r.problem(f"{path.name}: {text}")
    for text in check.warnings:
        r.warn(f"{path.name}: {text}")
    if not check.problems and not check.warnings:
        r.ok(f"{path.name}: {'; '.join(check.info[:1])}")
        check.info = check.info[1:]
    for text in check.info:
        r.info(f"{path.name}: {text}")


def check_recall(cfg: Config, r: Report) -> None:
    """The snapshots llm-harness reads (design 8.1), judged as llm-harness judges them. Counts only."""
    r.out("recall")
    wrong = recall.check_vectors()
    if wrong:
        r.problem(
            f"the fingerprint disagrees with the packaged vectors ({', '.join(wrong)}); reinstall memlane"
        )
    folder = cfg.recall_dir
    if not cfg.recall.snapshots:
        r.info(f"snapshots off ([recall] snapshots = false); llm-harness recalls nothing from {folder}")
        return
    r.info(f"snapshots in {folder}" + ("" if folder.is_dir() else " (none yet: `memlane recall --refresh`)"))
    if folder.is_dir() and _loose(folder):
        r.warn(f"{folder} is open to other users (chmod 700)")
    files = sorted(folder.glob("*.json")) if folder.is_dir() else []
    for path in files:
        _check_snapshot(path, r)
    if not (cfg.cloud_project.is_dir() or cfg.local_project.is_dir()):
        return
    have = {p.stem for p in files}
    for name in recall.store_names(cfg):
        if name not in have:
            r.warn(f"no snapshot for scope {name}: `memlane recall --refresh`")
        elif recall.stale(cfg, name):
            r.info(f"{name}.json is older than a note of its scope: `memlane recall --refresh`")
    short = recall.unguarded_local(cfg)
    if short:
        r.info(
            f"{len(short)} local fact(s) under {recall.WORDS} words: not guarded by the fingerprint"
            " (MEM-LOCAL catches copies of 8 words or more)"
        )


def check_metrics(cfg: Config, r: Report) -> None:
    r.out("metrics")
    if not cfg.metrics.enabled:
        r.info("off ([metrics] enabled = false or MEMLANE_METRICS=0); `memlane stats` has nothing new")
        return
    trouble = metrics.problem(cfg)
    if trouble:
        r.warn(f"{trouble}: no metrics are recorded")
    elif not cfg.metrics_file.exists() and not metrics.rotated(cfg.metrics_file).exists():
        r.warn(f"{cfg.metrics_file} is missing; the next recorded command writes it")
    else:
        r.ok(f"{cfg.metrics_file} (counts only; `memlane stats`)")


def _store_notes(counts: Counter[tuple[str, str]]) -> dict[str, int]:
    """Notes per scope slug, both projects together; notes outside a scope folder are left out."""
    out: Counter[str] = Counter()
    for (scope, _sensitivity), n in counts.items():
        if scope != "?":
            out[recall.file_scope(scope)] += n
    return dict(out)


def run(cfg: Config, call_bm: bool = False, out: Out = print, runner: bm.Runner = bm.run) -> int:
    r = Report(out)
    r.out(f"memlane {__version__}")
    check_paths(cfg, r)
    r.out("store")
    counts = check_project(cfg.cloud_project, "cloud", r)
    counts += check_project(cfg.local_project, "local", r)
    check_state(cfg, r)
    check_scan(cfg, r)
    check_observe(cfg, r)
    check_recall(cfg, r)
    check_bm(cfg, r, call_bm, runner)
    check_metrics(cfg, r)
    r.out(f"{r.problems} problem(s), {r.warnings} warning(s)")
    for slug, n in _store_notes(counts).items():
        metrics.scope_counts(slug, {"store_notes": n})
    metrics.count(problems=r.problems, warnings=r.warnings)
    return 1 if r.problems else 0
