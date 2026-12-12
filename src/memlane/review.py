"""`memlane review`: find facts that went stale, let a local model propose fixes, apply only what is accepted.

Design section 6 and phase P5.

- `review propose --no-model` lists candidates found without a model: stale facts (not reviewed for 90 days
  and naming versions, dates, "currently"/"now", ports, paths or counts), pairs of near-duplicates in one
  scope (mutual top 3 by word-shingle overlap), facts whose `source` file changed, inbox facts without a
  scope, and `local` facts under 8 words (the fingerprint in tools/privacy_guard.py does not guard them).
  It prints paths and reasons, never a fact's text.
- `review propose` sends the candidates, one scope at a time in batches of at most 6,000 characters, to the
  configured model through P4's client (the llm-harness profile checks `/route/explain` first and needs
  `x-harness-backend: local` on every answer). `local` facts are sent only on that locked route. The
  observer's queued `add` proposals join the review without a model call. The result is
  `<state>/review/<date>.json` and `.md`, numbered, old and new text side by side.
- `review apply --accept 1,4 --reject 2` changes only accepted items: atomic writes checked against the
  SHA-256 recorded at proposal time (a note edited since is skipped, never overwritten), deleted facts go to
  quarantine, changed notes get `reviewed: <today>`, then one git commit per changed store project and one
  `bm project index` per changed project. Rejected items are not proposed again for 90 days.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from importlib import resources
from pathlib import Path
from typing import Any

from . import bm, frontmatter, observe, paths, recall, scopes, store
from .config import Config
from .migrate import UNSCOPED, _mentions, sha256_file
from .model import Client, ModelError, Transport, http_transport
from .scan import Scanner, quarantine

PROMPT_VERSION = "v1"
STALE_DAYS = 90
REJECT_DAYS = 90
SHORT_WORDS = recall.WORDS
MAX_BATCH_CHARS = 6000
MAX_ANSWER_CHARS = 8000
MAX_NEW_TEXT = 1000
SIMILAR_MIN = 0.35  # Jaccard of 2-word shingles
SIMILAR_TOP = 3
FACT_FOLDERS = ("global", "projects", "inbox")
ACTIONS = ("edit", "merge", "delete", "rescope", "add")
_REVIEW_NAME = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:-(\d+))?\.json$")
_WORD = re.compile(r"\w+")
_CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f]+")  # every control character but the newline

VOLATILE: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("version", re.compile(r"\bv?\d+\.\d+(?:\.\d+)*\b")),
    ("date", re.compile(r"\b(?:19|20)\d\d-\d\d(?:-\d\d)?\b|\b(?:19|20)\d\d\b")),
    ("now", re.compile(r"\b(?:currently|now|at the moment|as of|these days|latest)\b", re.IGNORECASE)),
    ("port", re.compile(r"\bport\s*\d{2,5}\b|(?<![\w/]):\d{2,5}\b|\w:\d{2,5}\b", re.IGNORECASE)),
    ("path", re.compile(r"(?:~|\B/|\b[\w.-]+/)[\w.-]+/[\w./-]*")),
    ("count", re.compile(r"\b\d+\s+[a-z]+s\b", re.IGNORECASE)),
)

Out = Callable[[str], None]


# --- where things live -------------------------------------------------------------------------


def review_dir(cfg: Config) -> Path:
    return cfg.state_dir / "review"


def rejected_file(cfg: Config) -> Path:
    return review_dir(cfg) / "rejected.jsonl"


def _today(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(now))


def reviews(cfg: Config) -> list[Path]:
    """Review files, oldest first (`2026-12-10.json`, `2026-12-10-2.json`, ...)."""
    found = []
    for path in review_dir(cfg).glob("*.json"):
        m = _REVIEW_NAME.match(path.name)
        if m:
            found.append(((m.group(1), int(m.group(2) or 1)), path))
    return [p for _, p in sorted(found)]


def new_review_path(cfg: Config, day: str) -> Path:
    path = review_dir(cfg) / f"{day}.json"
    n = 2
    while path.exists():
        path = review_dir(cfg) / f"{day}-{n}.json"
        n += 1
    return path


def find_review(cfg: Config, name: str | None) -> Path | None:
    """A review by name (`2026-12-10`, `2026-12-10-2` or the file name), or the newest."""
    if not name:
        found = reviews(cfg)
        return found[-1] if found else None
    stem = name.removesuffix(".json").removesuffix(".md")
    path = review_dir(cfg) / f"{stem}.json"
    return path if _REVIEW_NAME.match(path.name) and path.is_file() else None


# --- facts -------------------------------------------------------------------------------------


@dataclass
class Fact:
    rel: str  # path in the store, like memory/global/editor.md
    path: Path
    project: str  # memory | memory-local
    scope: str  # global | project:<slug> | unscoped
    local: bool
    text: str
    sha256: str
    meta: dict[str, Any]
    mtime: float
    reasons: list[str] = field(default_factory=list)

    @property
    def project_slug(self) -> str:
        return self.scope.partition(":")[2] if self.scope.startswith("project:") else ""


def _scope_of(parts: tuple[str, ...]) -> str:
    if parts[0] == "global":
        return "global"
    if parts[0] == "projects" and len(parts) > 2 and scopes.valid_slug(parts[1]):
        return f"project:{parts[1]}"
    return UNSCOPED


def load_facts(cfg: Config) -> list[Fact]:
    """Every fact note in both store projects: global/, projects/<slug>/ and inbox/ (not history/)."""
    facts = []
    for project in (cfg.cloud_project, cfg.local_project):
        for path in store.iter_md(project):
            parts = path.relative_to(project).parts
            if parts[0] not in FACT_FOLDERS:
                continue
            note = store.read_note(path)
            if note is None or note.type == "session" or not note.text:
                continue
            facts.append(
                Fact(
                    rel=str(path.relative_to(cfg.store)),
                    path=path,
                    project=project.name,
                    scope=_scope_of(parts),
                    local=project.name == paths.PROJECT_LOCAL or note.sensitivity != "cloud",
                    text=note.text,
                    sha256=sha256_file(path),
                    meta=note.meta,
                    mtime=note.mtime,
                )
            )
    return facts


# --- candidates without a model ----------------------------------------------------------------


def _day(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def last_reviewed(fact: Fact) -> date:
    """`reviewed:`, else `created:` or `date:`, else the file's modification day."""
    for key in ("reviewed", "created", "date"):
        day = _day(frontmatter.get(fact.meta, key))
        if day is not None:
            return day
    return datetime.fromtimestamp(fact.mtime).date()


def volatile(text: str) -> list[str]:
    return [name for name, pattern in VOLATILE if pattern.search(text)]


def shingles(text: str) -> set[str]:
    words = [w.lower() for w in _WORD.findall(text)]
    if len(words) < 2:
        return set(words)
    return {f"{a} {b}" for a, b in zip(words, words[1:], strict=False)}


def similar_pairs(facts: list[Fact]) -> list[tuple[int, int, float]]:
    """(i, j, score) for facts in the same store project and scope that are in each other's top 3."""
    groups: dict[tuple[str, str], list[int]] = defaultdict(list)
    for i, f in enumerate(facts):
        groups[(f.project, f.scope)].append(i)
    sets = [shingles(f.text) for f in facts]
    pairs = []
    for members in groups.values():
        top: dict[int, dict[int, float]] = {}
        for i in members:
            scored = []
            for j in members:
                if i == j or not sets[i] or not sets[j]:
                    continue
                score = len(sets[i] & sets[j]) / len(sets[i] | sets[j])
                if score >= SIMILAR_MIN:
                    scored.append((score, j))
            scored.sort(key=lambda s: (-s[0], facts[s[1]].rel))
            top[i] = {j: s for s, j in scored[:SIMILAR_TOP]}
        for i in members:
            for j, score in top[i].items():
                if i < j and i in top[j]:
                    pairs.append((i, j, round(score, 2)))
    return pairs


def _source_changed(fact: Fact) -> bool:
    source = frontmatter.get(fact.meta, "source")
    recorded = frontmatter.get(fact.meta, "source_sha256")
    if not isinstance(source, str) or not isinstance(recorded, str) or not source.startswith(("/", "~")):
        return False
    path = Path(source).expanduser()
    try:
        return sha256_file(path) != recorded
    except OSError:
        return True  # gone or unreadable


def find_candidates(facts: list[Fact], now: float) -> list[Fact]:
    """Set `reasons` on every fact that needs a look and return those facts, in store order."""
    today = datetime.fromtimestamp(now).date()
    for f in facts:
        f.reasons = []
        kinds = volatile(f.text)
        if kinds and (today - last_reviewed(f)).days >= STALE_DAYS:
            f.reasons.append("stale:" + ",".join(kinds))
        if _source_changed(f):
            f.reasons.append("source-changed")
        if f.scope == UNSCOPED:
            f.reasons.append("unscoped")
        if f.local and len(recall.words_of(f.text)) < SHORT_WORDS:  # as the fingerprint counts them
            f.reasons.append("short-local")
    for i, j, score in similar_pairs(facts):
        facts[i].reasons.append(f"similar:{facts[j].rel}:{score}")
        facts[j].reasons.append(f"similar:{facts[i].rel}:{score}")
    return [f for f in facts if f.reasons]


# --- remembered rejections ---------------------------------------------------------------------


def proposal_key(p: Mapping[str, Any]) -> str:
    if p["action"] == "add":
        return f"add:{p.get('queue_id')}"
    return f"{p['action']}:" + "|".join(sorted(n["path"] for n in p["notes"]))


def rejected_keys(cfg: Config, now: float) -> set[str]:
    keys = set()
    for row in observe.read_jsonl(rejected_file(cfg)):
        at = row.get("at")
        try:
            when = datetime.fromisoformat(str(at).replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        if now - when < REJECT_DAYS * 86400:
            keys.add(str(row.get("key")))
    return keys


# --- the model step ----------------------------------------------------------------------------


def schema() -> dict[str, Any]:
    text = (
        resources.files("memlane.prompts").joinpath(f"review.{PROMPT_VERSION}.schema.json").read_text("utf-8")
    )
    data: dict[str, Any] = json.loads(text)
    return data


def prompt() -> str:
    return resources.files("memlane.prompts").joinpath(f"review.{PROMPT_VERSION}.md").read_text("utf-8")


def _hint(reason: str) -> str:
    return reason.split(":", 1)[0]


def batches(candidates: list[Fact]) -> list[list[Fact]]:
    """One store project and scope per batch, at most MAX_BATCH_CHARS of fact text in each."""
    groups: dict[tuple[str, str], list[Fact]] = defaultdict(list)
    for f in candidates:
        groups[(f.project, f.scope)].append(f)
    out: list[list[Fact]] = []
    for key in sorted(groups):
        batch: list[Fact] = []
        size = 0
        for f in groups[key]:
            if batch and size + len(f.text) > MAX_BATCH_CHARS:
                out.append(batch)
                batch, size = [], 0
            batch.append(f)
            size += len(f.text)
        if batch:
            out.append(batch)
    return out


def batch_text(batch: list[Fact]) -> str:
    lines = [f'<facts scope="{batch[0].scope}">']
    for n, f in enumerate(batch, start=1):
        hints = ", ".join(sorted({_hint(r) for r in f.reasons}))
        lines.append(f"[f{n}] ({hints}) {f.text}")
    lines.append("</facts>")
    return "\n".join(lines)


def clean_text(text: Any) -> str:
    """A fact's new text: no control characters but newlines, no wiki links, at most MAX_NEW_TEXT."""
    value = _CONTROL.sub(" ", str(text)).replace("[[", "(").replace("]]", ")")
    return "\n".join(line.rstrip() for line in value.strip().splitlines())[:MAX_NEW_TEXT].strip()


def rescope_refusal(fact: Fact, scope: str) -> str | None:
    """Why a fact may not move to `scope`, or None. The rule is "own project only" (commit d97bc98)."""
    if scope == fact.scope:
        return "the same scope"
    if scope == "global":
        return None
    kind, _, slug = scope.partition(":")
    if kind != "project" or not scopes.valid_slug(slug):
        return "not a scope"
    if fact.project_slug:
        return f"it belongs to project {fact.project_slug}"
    if not _mentions(fact.text, slug):
        return f"its text does not name {slug}"
    return None


def _note_ref(f: Fact) -> dict[str, Any]:
    return {"path": f.rel, "sha256": f.sha256, "old_text": f.text, "local": f.local, "scope": f.scope}


def check_proposal(
    raw: Mapping[str, Any], batch: list[Fact], used: set[str], scanner: Scanner
) -> dict[str, Any] | str:
    """A proposal for the review file, or why it was dropped."""
    action = raw["action"]
    ids = raw["ids"]
    by_id = {f"f{n}": f for n, f in enumerate(batch, start=1)}
    if action == "keep":
        return "keep"
    if not ids or len(set(ids)) != len(ids) or any(i not in by_id for i in ids):
        return "unknown ids"
    facts = [by_id[i] for i in ids]
    if any(f.rel in used for f in facts):
        return "a fact already in another proposal"
    counts = {"edit": (1, 1), "rescope": (1, 1), "merge": (2, len(ids)), "delete": (1, len(ids))}
    low, high = counts[action]
    if not low <= len(ids) <= high:
        return f"{action} with {len(ids)} id(s)"
    p: dict[str, Any] = {"action": action, "source": "model", "why": observe.clean(raw.get("why", ""))}
    p["notes"] = [_note_ref(f) for f in facts]
    if action in ("edit", "merge"):
        new_text = clean_text(raw.get("new_text", ""))
        if not new_text or (action == "edit" and new_text == facts[0].text):
            return "no new text"
        if scanner.scan_text(new_text):
            return "scan hit in the new text"
        p["new_text"] = new_text
    if action == "rescope":
        scope = str(raw.get("scope", "")).strip()
        refusal = rescope_refusal(facts[0], scope)
        if refusal:
            return f"rescope refused: {refusal}"
        p["scope"] = scope
    used.update(f.rel for f in facts)
    return p


# --- queued adds from the observer -------------------------------------------------------------


def _norm(text: str) -> str:
    return " ".join(text.split()).lower()


def queued_adds(cfg: Config, facts: list[Fact], scanner: Scanner) -> tuple[list[dict[str, Any]], int]:
    """The observer's `add` rows as proposals, and how many rows were ignored (malformed or a scan hit)."""
    known = {(f.project, f.scope, _norm(f.text)) for f in facts}
    out = []
    ignored = 0
    seen: set[str] = set()
    for row in observe.read_jsonl(observe.queue_file(cfg)):
        text = clean_text(row.get("text", "")) if isinstance(row.get("text"), str) else ""
        scope = str(row.get("scope", ""))
        project = row.get("project")
        local = row.get("sensitivity") != "cloud"
        ok = (
            row.get("kind") == "add"
            and isinstance(row.get("id"), str)
            and text
            and project in paths.PROJECTS
            and store.scope_dir(Path(), scope) is not None
            and (project == paths.PROJECT_CLOUD) != local
            and not scanner.scan_text(text)
        )
        if not ok:
            ignored += 1
            continue
        if row["id"] in seen or (project, scope, _norm(text)) in known:
            continue  # already proposed in this review, or already a fact (an earlier accept)
        seen.add(row["id"])
        out.append(
            {
                "action": "add",
                "source": "queue",
                "queue_id": row["id"],
                "why": f"proposed by the observer ({observe.clean(row.get('source', ''), 60)})",
                "notes": [],
                "new_text": text,
                "scope": scope,
                "project": project,
                "local": local,
                "origin": observe.clean(row.get("source", ""), 80),
            }
        )
    return out, ignored


# --- propose -----------------------------------------------------------------------------------


@dataclass
class ProposeResult:
    status: str  # ok | idle | busy | off | refused | offline | route | error
    message: str = ""
    path: Path | None = None
    candidates: list[Fact] = field(default_factory=list)
    proposals: int = 0
    dropped: dict[str, int] = field(default_factory=dict)


def _drop(dropped: dict[str, int], reason: str) -> None:
    dropped[reason] = dropped.get(reason, 0) + 1


def _model_proposals(
    cfg: Config, candidates: list[Fact], scanner: Scanner, transport: Transport, dropped: dict[str, int]
) -> list[dict[str, Any]]:
    """Ask the model, one batch at a time. ModelError other than bad-answer goes up: nothing is written."""
    locked = cfg.model.profile == "llm-harness"
    sendable = []
    for f in candidates:
        if f.local and not locked:
            _drop(dropped, "local fact kept back (only the llm-harness locked route may see local facts)")
        elif scanner.scan_text(f.text):
            _drop(dropped, "fact with a scan hit kept back")
        elif len(f.text) > MAX_BATCH_CHARS:
            _drop(dropped, "fact too long for one batch")
        else:
            sendable.append(f)
    if not sendable:
        return []
    client = Client(cfg.model, transport)
    spec = schema()
    used: set[str] = set()
    out: list[dict[str, Any]] = []
    for batch in batches(sendable):
        try:
            answer = observe.parse_answer(
                client.chat(prompt(), batch_text(batch), max_tokens=2000), spec, MAX_ANSWER_CHARS
            )
        except ModelError as exc:
            if exc.kind != "bad-answer":
                raise
            _drop(dropped, "batch with a bad answer")
            continue
        for raw in answer["proposals"]:
            checked = check_proposal(raw, batch, used, scanner)
            if isinstance(checked, str):
                if checked != "keep":
                    _drop(dropped, f"proposal dropped: {checked}")
            else:
                out.append(checked)
    return out


def propose(
    cfg: Config,
    scanner: Scanner,
    transport: Transport = http_transport,
    now: float | None = None,
) -> ProposeResult:
    now = time.time() if now is None else now
    with observe.run_lock(cfg, review_dir(cfg)) as held:
        if not held:
            return ProposeResult("busy", "another review command is running")
        if not cfg.model.configured:
            return ProposeResult(
                "off",
                "no model is configured: run `memlane init --model`, or use `review propose --no-model`",
            )
        facts = load_facts(cfg)
        candidates = find_candidates(facts, now)
        result = ProposeResult("ok", candidates=candidates)
        try:
            found = _model_proposals(cfg, candidates, scanner, transport, result.dropped)
        except ModelError as exc:
            return ProposeResult(exc.kind, exc.line(), candidates=candidates)
        adds, ignored = queued_adds(cfg, facts, scanner)
        if ignored:
            result.dropped["queue rows ignored (malformed or a scan hit)"] = ignored
        skip = rejected_keys(cfg, now)
        proposals: list[dict[str, Any]] = []
        for p in found + adds:
            if proposal_key(p) in skip:
                _drop(result.dropped, "rejected in the last 90 days")
                continue
            proposals.append({"n": len(proposals) + 1, **p, "status": "proposed"})
        if not proposals:
            result.status, result.message = "idle", "nothing to propose"
            return result
        path = new_review_path(cfg, _today(now))
        data = {
            "id": path.stem,
            "created": observe._iso(now),
            "prompt": f"review.{PROMPT_VERSION}",
            "model": cfg.model.profile,
            "candidates": [{"path": f.rel, "reasons": f.reasons, "local": f.local} for f in candidates],
            "dropped": result.dropped,
            "proposals": proposals,
        }
        save(path, data)
        result.path, result.proposals = path, len(proposals)
        return result


def save(path: Path, data: Mapping[str, Any]) -> None:
    observe.write_private(path, json.dumps(data, indent=2, sort_keys=True) + "\n")
    observe.write_private(path.with_suffix(".md"), render_md(data, include_local=True))


def load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


# --- the review as Markdown --------------------------------------------------------------------

HIDDEN = "(a local fact: its text is not shown here; `memlane review show --include-local` shows it)"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", "<br>") or " "


def _shown(text: str, local: bool, include_local: bool) -> str:
    return text if include_local or not local else HIDDEN


def render_md(data: Mapping[str, Any], include_local: bool = False) -> str:
    """Numbered proposals, old and new text side by side. Local facts' text only with include_local."""
    review_id = data.get("id", "")
    lines = [
        f"# memlane review {review_id}",
        "",
        f"Created {data.get('created')} with the {data.get('model')} profile.",
        "Nothing changes until you accept:",
        "",
        f"    memlane review apply --review {review_id} --accept 1,3 --reject 2",
        "",
    ]
    for p in data.get("proposals", []):
        status = "" if p.get("status") == "proposed" else f" [{p.get('status')}]"
        local = bool(p.get("local")) or any(n.get("local") for n in p.get("notes", []))
        where = ", ".join(n["path"] for n in p.get("notes", [])) or f"new fact in {p.get('project')}"
        lines += [f"## {p['n']}. {p['action']}: {where}{status}", ""]
        if p.get("why"):
            lines += [f"Why: {p['why']}", ""]
        if p.get("scope") and p["action"] in ("rescope", "add"):
            lines += [f"Scope: {p['scope']}", ""]
        if p.get("status_reason"):
            lines += [f"Result: {p['status_reason']}", ""]
        old = "\n\n".join(n["old_text"] for n in p.get("notes", []))
        new = p.get("new_text", "(quarantined)" if p["action"] == "delete" else "(unchanged)")
        lines += [
            "| old | new |",
            "| --- | --- |",
            f"| {_cell(_shown(old, local, include_local))} | {_cell(_shown(new, local, include_local))} |",
            "",
        ]
    candidates = data.get("candidates", [])
    if candidates:
        lines += ["## Candidates found without a model", ""]
        lines += [f"- {c['path']}: {', '.join(c['reasons'])}" for c in candidates]
        lines.append("")
    for reason, count in sorted(data.get("dropped", {}).items()):
        lines.append(f"- not proposed: {count} x {reason}")
    return "\n".join(lines).rstrip() + "\n"


def candidate_lines(candidates: Iterable[Fact]) -> list[str]:
    """The `--no-model` listing: path, sensitivity and reasons; never the text."""
    return [f"{f.rel}  [{'local' if f.local else 'cloud'}]  {', '.join(f.reasons)}" for f in candidates]


# --- apply -------------------------------------------------------------------------------------


@dataclass
class ApplyResult:
    status: str  # ok | busy | error
    message: str = ""
    lines: list[str] = field(default_factory=list)
    changed: dict[str, set[str]] = field(default_factory=dict)  # store project -> paths in it
    commits: list[str] = field(default_factory=list)


def parse_numbers(text: str | None) -> list[int]:
    if not text:
        return []
    out = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if not part.isdigit():
            raise ValueError(f"not a proposal number: {part!r}")
        out.append(int(part))
    return out


class Skip(Exception):
    """This proposal is not applied; nothing of it was changed."""


def _unique(path: Path) -> Path:
    n = 2
    candidate = path
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}-{n}{path.suffix}")
        n += 1
    return candidate


def _file_name(text: str) -> str:
    words = _WORD.findall(text.lower())[:6]
    return (re.sub(r"[^a-z0-9]+", "-", "-".join(words)).strip("-")[:60] or "fact") + ".md"


class Applier:
    def __init__(self, cfg: Config, scanner: Scanner, now: float, dry_run: bool) -> None:
        self.cfg = cfg
        self.scanner = scanner
        self.today = _today(now)
        self.dry_run = dry_run
        self.changed: dict[str, set[str]] = defaultdict(set)

    def _path(self, rel: str) -> Path:
        path = (self.cfg.store / rel).resolve()
        if not path.is_relative_to(self.cfg.store.resolve()):
            raise Skip(f"{rel} is outside the store")
        return path

    def check(self, p: Mapping[str, Any]) -> list[tuple[Path, str]]:
        """(path, current content) for every note of the proposal, when none changed since the proposal."""
        out = []
        for ref in p["notes"]:
            path = self._path(ref["path"])
            try:
                current = sha256_file(path)
            except OSError as exc:
                raise Skip(f"{ref['path']} is gone") from exc
            if current != ref["sha256"]:
                raise Skip(f"{ref['path']} changed since the proposal; edit it by hand or propose again")
            out.append((path, path.read_text(encoding="utf-8")))
        return out

    def _scan(self, content: str, where: str) -> None:
        hits = self.scanner.scan_text(content)
        if hits:
            raise Skip(f"scan hit in the new {where}: {', '.join(sorted({h.rule_id for h in hits}))}")

    def _mark(self, path: Path) -> None:
        rel = path.relative_to(self.cfg.store)
        self.changed[rel.parts[0]].add(str(rel.relative_to(rel.parts[0])))

    def _write(self, path: Path, content: str) -> None:
        if not self.dry_run:
            observe.write_private(path, content)
        self._mark(path)

    def _quarantine(self, path: Path) -> None:
        if not self.dry_run:
            quarantine(path, self.cfg.store, self.cfg.state_dir)
        self._mark(path)

    def apply(self, p: Mapping[str, Any]) -> str:
        """What was done, in one line; Skip when nothing could be done."""
        notes = self.check(p)
        reviewed = {"reviewed": self.today}
        action = p["action"]
        if action in ("edit", "merge"):
            path, old = notes[0]
            content = frontmatter.set_fields(frontmatter.replace_body(old, p["new_text"]), reviewed)
            self._scan(content, "note")
            self._write(path, content)
            for other, _ in notes[1:]:
                self._quarantine(other)
            return f"{action} {', '.join(n['path'] for n in p['notes'])}"
        if action == "delete":
            for path, _ in notes:
                self._quarantine(path)
            return f"quarantined {', '.join(n['path'] for n in p['notes'])}"
        if action == "rescope":
            path, old = notes[0]
            project = self._path(p["notes"][0]["path"].split("/", 1)[0])
            folder = store.scope_dir(project, p["scope"])
            if folder is None:
                raise Skip(f"bad scope {p['scope']}")
            target = _unique(folder / path.name)
            self._write(target, frontmatter.set_fields(old, {"scope": p["scope"], **reviewed}))
            if not self.dry_run:
                path.unlink()
            self._mark(path)
            return f"moved {p['notes'][0]['path']} to {target.relative_to(self.cfg.store)}"
        if action == "add":
            folder = store.scope_dir(self._path(p["project"]), p["scope"])
            if folder is None:
                raise Skip(f"bad scope {p['scope']}")
            target = _unique(folder / _file_name(p["new_text"]))
            fields = {
                "title": " ".join(p["new_text"].split()[:10]),
                "type": "fact",
                "scope": p["scope"],
                "sensitivity": "local" if p["local"] else "cloud",
                "source": p.get("origin") or "observer",
                "created": self.today,
                **reviewed,
            }
            content = frontmatter.set_fields(p["new_text"].strip() + "\n", fields)
            self._scan(content, "note")
            self._write(target, content)
            return f"added {target.relative_to(self.cfg.store)}"
        raise Skip(f"unknown action {action}")


def _git(project: Path, *args: str, runner: bm.Runner) -> bm.Result:
    return runner(["git", "-C", str(project), *args], dict(os.environ))


def commit(cfg: Config, project_name: str, rels: set[str], message: str, runner: bm.Runner) -> str:
    """One commit of exactly these paths in one store project; a line saying what happened."""
    project = cfg.store / project_name
    if not (project / ".git").exists():
        return f"{project_name}: not a git repository, nothing committed"
    wanted = []
    for rel in sorted(rels):
        if (project / rel).exists() or _git(project, "ls-files", "--", rel, runner=runner).out.strip():
            wanted.append(rel)
    if not wanted:
        return f"{project_name}: nothing tracked changed"
    added = _git(project, "add", "-A", "--", *wanted, runner=runner)
    if added.code != 0:
        return f"{project_name}: git add failed (exit {added.code})"
    done = _git(project, "commit", "-q", "-m", message, "--", *wanted, runner=runner)
    if done.code != 0:
        return f"{project_name}: git commit failed (exit {done.code}); the files changed, commit them by hand"
    head = _git(project, "rev-parse", "--short", "HEAD", runner=runner).out.strip()
    return f"{project_name}: committed {head}"


def _trim_queue(cfg: Config, ids: set[str]) -> bool:
    """Drop these ids from the observer's queue, under the observer's lock; False when it is busy."""
    if not ids:
        return True
    with observe.run_lock(cfg) as held:
        if not held:
            return False
        rows = [r for r in observe.read_jsonl(observe.queue_file(cfg)) if r.get("id") not in ids]
        text = "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)
        observe.write_private(observe.queue_file(cfg), text)
        return True


def apply(
    cfg: Config,
    scanner: Scanner,
    accept: list[int],
    reject: list[int],
    name: str | None = None,
    dry_run: bool = False,
    runner: bm.Runner = bm.run,
    now: float | None = None,
) -> ApplyResult:
    now = time.time() if now is None else now
    with observe.run_lock(cfg, review_dir(cfg)) as held:
        if not held:
            return ApplyResult("busy", "another review command is running")
        path = find_review(cfg, name)
        if path is None:
            return ApplyResult(
                "error", f"no review {name}" if name else "no review yet: run `memlane review propose`"
            )
        data = load(path)
        by_n = {p["n"]: p for p in data["proposals"]}
        problems = _number_problems(data["id"], by_n, accept, reject)
        if problems:
            return ApplyResult("error", "; ".join(problems))
        if not accept and not reject:
            return ApplyResult("error", "nothing to do: give --accept and/or --reject")
        applier = Applier(cfg, scanner, now, dry_run)
        result = ApplyResult("ok")
        done_ids: set[str] = set()
        rejected_rows = []
        for n in accept:
            p = by_n[n]
            try:
                line = applier.apply(p)
            except Skip as exc:
                result.lines.append(f"{n} skipped: {exc}")
                p["status"], p["status_reason"] = "skipped", str(exc)
                continue
            result.lines.append(f"{n} {'would be ' if dry_run else ''}applied: {line}")
            p["status"], p["status_reason"] = "applied", f"{line} ({_today(now)})"
            if p.get("queue_id"):
                done_ids.add(p["queue_id"])
        for n in reject:
            p = by_n[n]
            result.lines.append(f"{n} rejected: not proposed again for {REJECT_DAYS} days")
            p["status"], p["status_reason"] = "rejected", _today(now)
            rejected_rows.append({"key": proposal_key(p), "at": observe._iso(now), "review": data["id"]})
            if p.get("queue_id"):
                done_ids.add(p["queue_id"])
        result.changed = {k: set(v) for k, v in applier.changed.items()}
        if dry_run:
            result.lines.append("dry run: nothing was changed")
            return result
        save(path, data)
        observe._append_jsonl(rejected_file(cfg), rejected_rows)
        result.commits = _commit_all(cfg, data, set(accept), result.changed, runner)
        observe.reindex_changed(cfg, set(result.changed), runner)
        if not _trim_queue(cfg, done_ids):
            result.lines.append("the observer is running: its queue is trimmed by the next apply")
        return result


def _number_problems(
    review_id: str, by_n: Mapping[int, Mapping[str, Any]], accept: list[int], reject: list[int]
) -> list[str]:
    problems = [f"{n} is both accepted and rejected" for n in sorted(set(accept) & set(reject))]
    for n in sorted(set(accept) | set(reject)):
        if n not in by_n:
            problems.append(f"{review_id} has no proposal {n}")
        elif by_n[n]["status"] != "proposed":
            problems.append(f"proposal {n} is already {by_n[n]['status']}")
    return problems


def _commit_all(
    cfg: Config, data: Mapping[str, Any], accept: set[int], changed: Mapping[str, set[str]], runner: bm.Runner
) -> list[str]:
    """One commit per changed store project, naming the review and each applied proposal."""
    applied = [p for p in data["proposals"] if p["n"] in accept and p["status"] == "applied"]
    lines = []
    for project_name, rels in sorted(changed.items()):
        mine = [p for p in applied if _touches(p, project_name)]
        body = "\n".join(
            f"- {p['n']}. {p['action']}" + (f" ({p['scope']})" if p["action"] in ("rescope", "add") else "")
            for p in mine
        )
        message = f"memlane review {data['id']}: {len(mine)} change(s)\n\n{body}"
        lines.append(commit(cfg, project_name, rels, message, runner))
    return lines


def _touches(p: Mapping[str, Any], project_name: str) -> bool:
    if p["action"] == "add":
        return bool(p["project"] == project_name)
    return any(n["path"].split("/", 1)[0] == project_name for n in p["notes"])


def last_review(cfg: Config) -> tuple[str, int] | None:
    """(review id, open proposals) of the newest review, for doctor."""
    found = reviews(cfg)
    if not found:
        return None
    try:
        data = load(found[-1])
    except (OSError, ValueError):
        return (found[-1].stem, -1)
    return (found[-1].stem, sum(1 for p in data.get("proposals", []) if p.get("status") == "proposed"))
