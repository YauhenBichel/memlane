"""`memlane observe`: a history note for each finished session, written by a local model (design 7.2).

- `observe --mark` (SessionEnd hook) only writes a pending marker: no model, no network.
- `observe --pending` (SessionStart hook, detached) takes at most 3 markers, oldest first, reads the
  session's context-handoff notes (never the transcript), scans them, asks the model for a JSON record,
  validates and scans the answer, and writes `history/<slug>/<date>-<session-8>.md` directly.
  Lasting facts the model finds go to the review queue as `add` proposals; they are never written as facts.
- Unreachable model: the run stops at once and the markers stay. Nothing retries in a loop; no daemon.
- Markers older than `max_age_days`, or beyond `max_markers`, are dropped and counted for `doctor`.
- A file lock: a second run while one is going exits at once.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from . import bm, paths, scopes
from .config import Config
from .model import Client, ModelError, Transport, http_transport
from .scan import Scanner

PROMPT_VERSION = "v1"
MAX_ANSWER_CHARS = 3000
MAX_INPUT_CHARS = 12_000
MAX_SUMMARY_CHARS = 6000
MAX_PROPOSALS = 5
MAX_MARKER_BYTES = 16_384
AGENTS = ("claude-code", "local")
_SESSION_RE = re.compile(r"[\w-]{1,128}")
_RELATION_RE = re.compile(r"^[A-Za-z0-9][\w.\-/#@:]{0,99}$")
_THINK = re.compile(r"^\s*<think>.*?</think>", re.DOTALL)
_FENCE = re.compile(r"^\s*```[a-zA-Z]*\s*\n(.*)\n\s*```\s*$", re.DOTALL)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")

Out = Callable[[str], None]


# --- where things live -------------------------------------------------------------------------


def observe_dir(cfg: Config) -> Path:
    return cfg.state_dir / "observe"


def pending_dir(cfg: Config) -> Path:
    return observe_dir(cfg) / "pending"


def queue_file(cfg: Config) -> Path:
    return cfg.state_dir / "review" / "queue.jsonl"


def skipped_file(cfg: Config) -> Path:
    return observe_dir(cfg) / "skipped.jsonl"


def status_file(cfg: Config) -> Path:
    return observe_dir(cfg) / "status.json"


def session_dirname(session: str) -> str:
    """context-handoff's folder name for a session: the id itself when it is safe, else a hash."""
    if _SESSION_RE.fullmatch(session):
        return session
    return "h-" + hashlib.sha256(session.encode("utf-8")).hexdigest()[:32]


def short(session: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", session)[:8] or hashlib.sha256(session.encode()).hexdigest()[:8]


# --- small file helpers ------------------------------------------------------------------------


def write_private(path: Path, text: str) -> None:
    """Atomic write with mode 0600: a run killed half-way leaves the old file or none."""
    paths.make_private_dir(path.parent)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".memlane-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _append_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    paths.make_private_dir(path.parent)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, sort_keys=True) + "\n")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def load_status(cfg: Config) -> dict[str, Any]:
    try:
        data = json.loads(status_file(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_status(cfg: Config, **changes: Any) -> None:
    # Its own file, not state.json: the briefing hook writes state.json at the same session start.
    data = load_status(cfg)
    data.update(changes)
    write_private(status_file(cfg), json.dumps(data, indent=2, sort_keys=True) + "\n")


# --- markers -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Marker:
    path: Path
    session: str
    cwd: str
    marked_at: float
    agent: str


def mark(
    cfg: Config, session: str, cwd: str, agent: str = "claude-code", now: float | None = None
) -> Path | None:
    """Write a pending marker for a finished session; None when there is nothing to observe."""
    if not session or agent not in AGENTS:
        return None
    handoff = cfg.observe.handoff_dir
    if handoff is None or not handoff.is_dir():
        return None  # no context-handoff: observe is off, and doctor says so
    now = time.time() if now is None else now
    path = pending_dir(cfg) / f"{session_dirname(session)}.json"
    marker = {"session": session, "cwd": cwd, "marked_at": now, "agent": agent}
    write_private(path, json.dumps(marker, sort_keys=True) + "\n")
    prune(cfg, now)
    return path


def _read_marker(path: Path) -> Marker | None:
    try:
        if path.stat().st_size > MAX_MARKER_BYTES:
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    session, cwd, marked, agent = (
        raw.get("session"),
        raw.get("cwd", ""),
        raw.get("marked_at"),
        raw.get("agent"),
    )
    if not isinstance(session, str) or not session or not isinstance(cwd, str):
        return None
    if isinstance(marked, bool) or not isinstance(marked, (int, float)) or agent not in AGENTS:
        return None
    return Marker(path, session, cwd, float(marked), str(agent))


def markers(cfg: Config) -> list[Marker]:
    """Pending markers, oldest first. Unreadable marker files are removed."""
    folder = pending_dir(cfg)
    if not folder.is_dir():
        return []
    found = []
    for path in folder.glob("*.json"):
        marker = _read_marker(path)
        if marker is None:
            path.unlink(missing_ok=True)
        else:
            found.append(marker)
    return sorted(found, key=lambda m: (m.marked_at, m.path.name))


def prune(cfg: Config, now: float | None = None) -> int:
    """Drop markers older than max_age_days and the oldest beyond max_markers; count them."""
    now = time.time() if now is None else now
    pending = markers(cfg)
    cutoff = now - cfg.observe.max_age_days * 86400
    old = [m for m in pending if m.marked_at < cutoff]
    young = [m for m in pending if m.marked_at >= cutoff]
    extra = young[: max(0, len(young) - cfg.observe.max_markers)]
    dropped = old + extra
    for m in dropped:
        m.path.unlink(missing_ok=True)
    if dropped:
        before = load_status(cfg).get("dropped", 0)
        total = (before if isinstance(before, int) else 0) + len(dropped)
        _save_status(cfg, dropped=total, last_dropped=_iso(now))
    return len(dropped)


# --- input -------------------------------------------------------------------------------------


def _read_text(path: Path, limit: int) -> str:
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            text = fh.read(4 * limit + 1)
    except OSError:
        return ""
    return text[-limit:]


def _summary_number(path: Path) -> int:
    tail = path.stem.rpartition("-")[2]
    return int(tail) if tail.isdigit() else -1


def read_input(session_dir: Path) -> str:
    """The newest compaction summary and the tail of note.md (MAX_INPUT_CHARS). Never the transcript."""
    if not session_dir.is_dir():
        return ""
    summaries = sorted(session_dir.glob("summary-*.md"), key=_summary_number)
    parts = []
    if summaries:
        parts.append("## Latest compaction summary\n" + _read_text(summaries[-1], MAX_SUMMARY_CHARS).strip())
    used = sum(len(p) for p in parts)
    note = session_dir / "note.md"
    if note.is_file():
        parts.append("## Session note\n" + _read_text(note, MAX_INPUT_CHARS - used - 40).strip())
    return "\n\n".join(p for p in parts if p.strip())


def _meta(session_dir: Path) -> dict[str, Any]:
    try:
        data = json.loads(_read_text(session_dir / "meta.json", 65_536))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


# --- the model's answer ------------------------------------------------------------------------


def schema() -> dict[str, Any]:
    text = (
        resources.files("memlane.prompts")
        .joinpath(f"observe.{PROMPT_VERSION}.schema.json")
        .read_text("utf-8")
    )
    data: dict[str, Any] = json.loads(text)
    return data


def prompt() -> str:
    return resources.files("memlane.prompts").joinpath(f"observe.{PROMPT_VERSION}.md").read_text("utf-8")


_TYPES: dict[str, type | tuple[type, ...]] = {"object": dict, "array": list, "string": str}


def validate(value: Any, spec: Mapping[str, Any], where: str = "answer") -> list[str]:
    """Errors for the subset of JSON Schema the observer's schema uses (no dependency on jsonschema)."""
    errors: list[str] = []
    if "enum" in spec and value not in spec["enum"]:
        return [f"{where}: not one of {spec['enum']}"]
    kind = spec.get("type")
    if kind and not isinstance(value, _TYPES[kind]):
        return [f"{where}: not a{'n' if kind[0] in 'ao' else ''} {kind}"]
    if isinstance(value, str) and len(value) > spec.get("maxLength", len(value)):
        errors.append(f"{where}: longer than {spec['maxLength']}")
    if isinstance(value, list):
        errors += _validate_list(value, spec, where)
    if isinstance(value, dict):
        errors += _validate_object(value, spec, where)
    return errors


def _validate_list(value: list[Any], spec: Mapping[str, Any], where: str) -> list[str]:
    errors = []
    if len(value) > spec.get("maxItems", len(value)):
        errors.append(f"{where}: more than {spec['maxItems']} items")
    for i, item in enumerate(value):
        errors += validate(item, spec.get("items", {}), f"{where}[{i}]")
    return errors


def _validate_object(value: dict[str, Any], spec: Mapping[str, Any], where: str) -> list[str]:
    errors = [f"{where}: no {key}" for key in spec.get("required", []) if key not in value]
    for key, sub in spec.get("properties", {}).items():
        if key in value:
            errors += validate(value[key], sub, f"{where}.{key}")
    return errors


def parse_answer(
    raw: str, spec: Mapping[str, Any] | None = None, max_chars: int = MAX_ANSWER_CHARS
) -> dict[str, Any]:
    """The model's JSON record; ModelError `bad-answer` when it is not JSON, too long or off-schema.

    `spec` defaults to the observer's schema; `memlane review` passes its own.
    """
    text = _THINK.sub("", raw, count=1).strip()
    fenced = _FENCE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    if len(text) > max_chars:
        raise ModelError("bad-answer", f"the answer is {len(text)} characters; the limit is {max_chars}")
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ModelError("bad-answer", "the answer is not JSON") from exc
    errors = validate(data, schema() if spec is None else spec)
    if errors:
        raise ModelError("bad-answer", "; ".join(errors[:3]))
    assert isinstance(data, dict)  # noqa: S101 - validate() checked the type
    return data


def clean(text: Any, limit: int = 300) -> str:
    """One plain line: no control characters, no wiki links, at most `limit` characters."""
    line = _CONTROL.sub(" ", str(text)).replace("[[", "(").replace("]]", ")")
    return " ".join(line.split())[:limit].strip()


def _items(data: Mapping[str, Any], key: str, limit: int = 6) -> list[str]:
    return [c for c in (clean(v) for v in data.get(key) or []) if c][:limit]


# --- output ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Target:
    project: Path
    slug: str  # "" for a session outside any git repository
    date: str
    sid8: str

    @property
    def folder(self) -> str:
        return self.slug or "global"

    @property
    def relpath(self) -> str:
        return f"history/{self.folder}/{self.date}-{self.sid8}"

    @property
    def path(self) -> Path:
        return self.project / f"{self.relpath}.md"

    @property
    def sensitivity(self) -> str:
        return "local" if self.project.name == paths.PROJECT_LOCAL else "cloud"


def target_for(cfg: Config, marker: Marker, meta: Mapping[str, Any]) -> Target:
    project = cfg.local_project if marker.agent == "local" else cfg.cloud_project
    slug = ""
    for candidate in (marker.cwd, meta.get("anchor"), meta.get("first_cwd")):
        if isinstance(candidate, str) and candidate:
            root = scopes.git_root(Path(candidate))
            if root is not None:
                slug = scopes.slug_for(root, cfg.scopes)
                break
    date = time.strftime("%Y-%m-%d", time.localtime(marker.marked_at))
    return Target(project, slug, date, short(marker.session))


def render(target: Target, data: Mapping[str, Any]) -> str:
    title = f"Session {target.date} {target.sid8}" + (f" ({target.slug})" if target.slug else "")
    head = [
        "---",
        f"title: {json.dumps(title)}",
        "type: session",
        *([f"scope: project:{target.slug}"] if target.slug else []),
        f"sensitivity: {target.sensitivity}",
        f"date: {target.date}",
        f"source: observer:{target.sid8}",
        f"permalink: {target.relpath}",
        "---",
    ]
    body = [f"# {title}", "", "## Goal", "", clean(data.get("goal")) or "(not recorded)", "", "## Done", ""]
    body += [f"- {item}" for item in _items(data, "done")] or ["- (nothing recorded)"]
    body += ["", "## Decisions", ""]
    body += [f"- [decision] {item}" for item in _items(data, "decisions")] or ["- (none recorded)"]
    body += ["", "## Open", ""]
    body += [f"- [open] {item}" for item in _items(data, "open")] or ["- (nothing open)"]
    relations = [r for r in _items(data, "relates_to", 8) if _RELATION_RE.match(r)]
    if relations:
        body += ["", "## Relations", ""] + [f"- relates_to [[{r}]]" for r in relations]
    return "\n".join(head + body) + "\n"


def proposals(target: Target, data: Mapping[str, Any], scanner: Scanner, now: float) -> list[dict[str, Any]]:
    """`add` proposals for the review queue; a local session's facts are always `local`."""
    out = []
    for raw in (data.get("facts") or [])[:MAX_PROPOSALS]:
        text = clean(raw.get("text"))
        if not text or scanner.scan_text(text):
            continue
        scope = f"project:{target.slug}" if raw.get("scope") == "project" and target.slug else "global"
        local = target.sensitivity == "local" or raw.get("sensitivity") != "cloud"
        out.append(
            {
                "id": hashlib.sha256(f"{scope}\n{text}".encode()).hexdigest()[:12],
                "kind": "add",
                "text": text,
                "scope": scope,
                "sensitivity": "local" if local else "cloud",
                "project": target.project.name,
                "source": f"observer:{target.sid8}",
                "session_note": target.relpath,
                "proposed_at": _iso(now),
            }
        )
    return out


def queue(cfg: Config, rows: list[dict[str, Any]]) -> int:
    known = {r.get("id") for r in read_jsonl(queue_file(cfg))}
    fresh = [r for r in rows if r["id"] not in known]
    _append_jsonl(queue_file(cfg), fresh)
    return len(fresh)


# --- a run -------------------------------------------------------------------------------------


@dataclass
class RunResult:
    status: str  # ok | idle | off | busy | offline | refused | route | error
    message: str = ""
    written: list[Path] = field(default_factory=list)
    skipped: int = 0
    proposed: int = 0
    pending: int = 0


@contextlib.contextmanager
def run_lock(cfg: Config, folder: Path | None = None) -> Iterator[bool]:
    """True when this run holds the lock in `folder` (default: the observer's); False when another has it."""
    folder = observe_dir(cfg) if folder is None else folder
    paths.make_private_dir(folder)
    fd = os.open(folder / "lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True
    finally:
        os.close(fd)


def off_reason(cfg: Config) -> str | None:
    """Why observe cannot run at all, or None."""
    handoff = cfg.observe.handoff_dir
    if handoff is None or not handoff.is_dir():
        return f"context-handoff is not installed (no {handoff})"
    if not cfg.model.configured:
        return "no model is configured; run `memlane init --model`"
    return None


def _skip(cfg: Config, marker: Marker, reason: str, now: float, rules: list[str] | None = None) -> None:
    row: dict[str, Any] = {"session": short(marker.session), "reason": reason, "at": _iso(now)}
    if rules:
        row["rules"] = sorted(set(rules))
    _append_jsonl(skipped_file(cfg), [row])
    marker.path.unlink(missing_ok=True)


def reindex_changed(cfg: Config, projects: set[str], runner: bm.Runner) -> None:
    """One `bm project index` per changed store project, when bm is set up for it; silent otherwise."""
    exe = bm.find_bm(cfg)
    if exe is None:
        return
    for project in sorted(projects):
        if bm.config_dir_for(cfg, project).is_dir() and bm.check_config_dir(cfg, project) is None:
            runner(bm.reindex_argv(exe, project), bm.env_for(cfg, project))


def observe_one(
    cfg: Config, marker: Marker, client: Client, scanner: Scanner, now: float, result: RunResult
) -> None:
    """One session. ModelError for offline, route and server errors goes up: the run stops there."""
    handoff = cfg.observe.handoff_dir
    assert handoff is not None  # noqa: S101 - off_reason() checked it
    session_dir = handoff / session_dirname(marker.session)
    target = target_for(cfg, marker, _meta(session_dir))
    if target.path.exists():
        marker.path.unlink(missing_ok=True)  # done in an earlier run
        return
    text = read_input(session_dir)
    if not text:
        result.skipped += 1
        return _skip(cfg, marker, "no-notes", now)
    hits = scanner.scan_text(text)
    if hits:
        result.skipped += 1
        return _skip(cfg, marker, "scan-input", now, [h.rule_id for h in hits])
    try:
        data = parse_answer(client.chat(prompt(), f"<session>\n{text}\n</session>"))
    except ModelError as exc:
        if exc.kind != "bad-answer":
            raise
        result.skipped += 1
        return _skip(cfg, marker, "bad-answer", now)
    note = render(target, data)
    hits = scanner.scan_text(note)
    if hits:
        result.skipped += 1
        return _skip(cfg, marker, "scan-output", now, [h.rule_id for h in hits])
    write_private(target.path, note)
    result.written.append(target.path)
    result.proposed += queue(cfg, proposals(target, data, scanner, now))
    marker.path.unlink(missing_ok=True)


def run_pending(
    cfg: Config,
    scanner: Scanner,
    transport: Transport = http_transport,
    runner: bm.Runner = bm.run,
    now: float | None = None,
    max_n: int | None = None,
) -> RunResult:
    now = time.time() if now is None else now
    with run_lock(cfg) as held:
        if not held:
            return RunResult("busy", "another observer run is going")
        prune(cfg, now)
        pending = markers(cfg)
        reason = off_reason(cfg)
        if reason:
            _save_status(cfg, last_run=_iso(now), last_status="off", last_message=reason)
            return RunResult("off", reason, pending=len(pending))
        if not pending:
            return RunResult("idle", "nothing pending")
        result = RunResult("ok")
        try:
            client = Client(cfg.model, transport)
            for marker in pending[: max_n or cfg.observe.max_per_run]:
                observe_one(cfg, marker, client, scanner, now, result)
        except ModelError as exc:
            result.status, result.message = exc.kind, exc.line()
        result.pending = len(markers(cfg))
        changes: dict[str, Any] = {"last_run": _iso(now), "last_status": result.status}
        changes["last_message"] = result.message
        if result.status == "offline":
            changes["unreachable_since"] = load_status(cfg).get("unreachable_since") or _iso(now)
        else:
            changes["unreachable_since"] = None
        _save_status(cfg, **changes)
        if result.written:
            reindex_changed(cfg, {p.relative_to(cfg.store).parts[0] for p in result.written}, runner)
        return result
