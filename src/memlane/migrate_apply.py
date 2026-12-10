"""`migrate --apply` and `migrate --verify`: carry out an approved plan, then prove it.

Apply reads the plan that `migrate --plan` wrote (and the owner edited), and writes one note per
planned fact or merge group straight into the store, each an atomic file write:

    scope global          -> <project>/global/<name>.md
    scope project:<slug>  -> <project>/projects/<slug>/<name>.md
    scope unscoped        -> <project>/inbox/unscoped/<name>.md   (never briefed)

where <project> is `memory` for `sensitivity: cloud` (the default) and `memory-local` for `local`.
The plan's `scope` and `sensitivity` decide the folder; its `target` only gives the file name, so
an owner's edit of the scope cannot leave a note in the wrong folder.

Safety, in the order apply checks it:

- it only ever opens the source for reading; nothing under it is written, moved or deleted;
- each source file is read once and hashed; a file whose SHA-256 is not the plan's is skipped and
  reported, never written from stale data (a merge group with one changed member is skipped whole);
- refused entries are never written, and every new note is scanned again before it is written;
- if any note would replace a different file already in the store, nothing at all is written;
  a byte-identical note is left alone, so a second run changes nothing;
- `--dry-run` reports and writes nothing.

Then one git commit per changed store project (the same code as `review apply`) and one
`bm project index` per changed project when Basic Memory is set up (P0 C2); without it, nothing.

Verify recomputes every planned note from its source and checks the note's SHA-256, scope and
sensitivity, that no refused file reached the store, and that every original is still in place
with the plan's hash. Output names local notes only by entry number.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import bm, frontmatter, observe, paths, review, store
from .config import Config
from .migrate import UNSCOPED, _file_slug
from .scan import Scanner
from .scopes import valid_slug

SENSITIVITIES = ("cloud", "local")
# Claude Code's auto-memory types -> the store's note types (design section 2, note schema).
TYPE_MAP = {"feedback": "rule", "user": "preference", "project": "fact", "reference": "reference"}
_TARGET = re.compile(r"^memory/.+\.md$")
_STEM = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


class PlanError(ValueError):
    """The plan cannot be carried out as written; nothing was changed."""


@dataclass
class Item:
    """One note to write: a single fact or a merge group (its representative first)."""

    n: int  # the representative's entry number in the plan
    members: list[int]
    scope: str
    sensitivity: str
    rel: str = ""  # path in the store, like memory/global/editor.md

    @property
    def project(self) -> str:
        return paths.PROJECT_LOCAL if self.sensitivity == "local" else paths.PROJECT_CLOUD

    def label(self) -> str:
        """How output names this note: its path for cloud notes, only its number for local ones."""
        return f"#{self.n} (local note)" if self.sensitivity == "local" else self.rel


@dataclass
class Plan:
    path: Path
    source: Path
    created: str
    entries: list[dict[str, Any]]
    items: list[Item]

    def source_of(self, i: int) -> Path:
        e = self.entries[i]
        return self.source / str(e["folder"]) / "memory" / str(e["file"])


# --- reading and checking the plan ---------------------------------------------------------


def _is_fact(e: Mapping[str, Any]) -> bool:
    return str(e.get("category", "")).startswith("fact")


def _sensitivity(e: Mapping[str, Any], i: int) -> str:
    value = e.get("sensitivity") or "cloud"
    if value not in SENSITIVITIES:
        raise PlanError(f"entry {i}: sensitivity must be cloud or local, not {value!r}")
    return str(value)


def _check_scope(scope: Any, i: int) -> str:
    if scope in ("global", UNSCOPED):
        return str(scope)
    if isinstance(scope, str) and scope.startswith("project:") and valid_slug(scope.partition(":")[2]):
        return scope
    raise PlanError(f"entry {i}: bad scope {scope!r} (global, project:<slug> or {UNSCOPED})")


def _check_entry(e: Any, i: int) -> None:
    if not isinstance(e, dict):
        raise PlanError(f"entry {i} is not an object")
    for key in ("folder", "file"):
        part = e.get(key)
        if not isinstance(part, str) or not part or part.startswith("/") or ".." in Path(part).parts:
            raise PlanError(f"entry {i}: bad {key}")
    if not isinstance(e.get("sha256"), str):
        raise PlanError(f"entry {i}: no sha256")


def _groups(raw: Any, entries: list[dict[str, Any]]) -> list[list[int]]:
    """The plan's merge groups as lists of entry numbers; every member a fact, in one group only."""
    if not isinstance(raw, dict):
        raise PlanError("groups must be an object")
    seen: set[int] = set()
    out = []
    for key, members in sorted(raw.items(), key=lambda kv: str(kv[0])):
        if not isinstance(members, list) or not all(isinstance(m, int) for m in members):
            raise PlanError(f"group {key}: members must be entry numbers")
        for m in members:
            if not 0 <= m < len(entries) or not _is_fact(entries[m]):
                raise PlanError(f"group {key}: entry {m} is not a fact")
            if m in seen:
                raise PlanError(f"entry {m} is in two merge groups")
            seen.add(m)
        out.append(list(members))
    return out


def _items(entries: list[dict[str, Any]], groups: list[list[int]]) -> list[Item]:
    """One item per planned note. Refused entries are dropped, also from merge groups."""
    grouped = {m for g in groups for m in g}
    sets = [[m for m in g if not entries[m].get("refused")] for g in groups]
    sets += [[i] for i, e in enumerate(entries) if _is_fact(e) and i not in grouped and not e.get("refused")]
    items = []
    for members in sets:
        if not members:
            continue
        n = members[0]
        sens = [_sensitivity(entries[m], m) for m in members]
        # a merge group holding one local fact is local as a whole: never widen a fact's audience
        items.append(
            Item(n, members, _check_scope(entries[n].get("scope"), n), max(sens, key=SENSITIVITIES.index))
        )
    items.sort(key=lambda it: it.n)
    return items


def _folder(scope: str) -> str:
    if scope == "global":
        return "global"
    if scope == UNSCOPED:
        return "inbox/unscoped"
    return "projects/" + scope.partition(":")[2]


def _stem(e: Mapping[str, Any]) -> str:
    """The plan's file name when it is a plain one, else one made from the fact's name."""
    stem = Path(str(e.get("target") or "")).stem
    if _TARGET.match(str(e.get("target") or "")) and _STEM.match(stem):
        return stem
    return _file_slug(str(e.get("name") or Path(str(e["file"])).stem))


def _place(items: list[Item], entries: list[dict[str, Any]]) -> None:
    """A store path per item, in entry order, so the same plan always gives the same paths."""
    taken: set[str] = set()
    for it in items:
        base = f"{it.project}/{_folder(it.scope)}/{_stem(entries[it.n])}"
        rel, k = f"{base}.md", 2
        while rel in taken:
            rel, k = f"{base}-{k}.md", k + 1
        taken.add(rel)
        it.rel = rel


def load_plan(path: Path) -> Plan:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise PlanError(f"cannot read the plan {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise PlanError(f"{path} is not a memlane migration plan")
    source, created = data.get("source"), data.get("created")
    if not isinstance(source, str) or not source or not isinstance(created, str):
        raise PlanError(f"{path} has no source or created date")
    entries = data["entries"]
    for i, e in enumerate(entries):
        _check_entry(e, i)
    items = _items(entries, _groups(data.get("groups", {}), entries))
    _place(items, entries)
    src = Path(os.path.abspath(paths.expand(source)))
    return Plan(path, src, created, entries, items)


# --- one note --------------------------------------------------------------------------------


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_source(path: Path) -> bytes | None:
    """The file's bytes, read once (no symlinks); None when it is gone or unreadable."""
    try:
        if path.is_symlink():
            return None
        with path.open("rb") as fh:  # read only: the source is never opened for writing
            return fh.read()
    except OSError:
        return None


def permalink(rel: str) -> str:
    """Basic Memory's permalink for a note: its path in the project, without `.md`."""
    return rel.split("/", 1)[1].removesuffix(".md")


def render(plan: Plan, item: Item, raw: bytes) -> str:
    """The note for `item`, from the representative's bytes. Deterministic: the same plan and source
    always give the same bytes, which is what makes a re-run and `--verify` work."""
    e = plan.entries[item.n]
    text = raw.decode("utf-8")
    meta, body = frontmatter.parse(text)
    kind = str(e.get("type") or frontmatter.get(meta, "type") or "")
    fields: dict[str, str] = {
        "title": " ".join(str(e.get("name") or Path(e["file"]).stem).split()),
        "type": TYPE_MAP.get(kind, "fact"),
        "permalink": permalink(item.rel),
        "scope": item.scope,
        "sensitivity": item.sensitivity,
        "source": str(plan.source_of(item.n)),
        "source_sha256": str(e["sha256"]),
        "created": plan.created,
        "reviewed": plan.created,  # the owner approved the plan: that is a review (design section 2)
    }
    description = frontmatter.get(meta, "description")
    if isinstance(description, str) and description.strip():
        fields["description"] = " ".join(description.split())
    lines = ["---", *(f"{k}: {frontmatter.render_value(v)}" for k, v in fields.items())]
    others = item.members[1:]
    if others:
        lines.append("merged_from:")
        lines += [f"  - {frontmatter.render_value(str(plan.source_of(m)))}" for m in others]
    lines.append("---")
    return "\n".join(lines) + "\n" + body.strip() + "\n"


# --- apply -----------------------------------------------------------------------------------


@dataclass
class Prepared:
    item: Item
    status: str  # write | same | skip | conflict
    content: str = ""
    reason: str = ""


@dataclass
class ApplyResult:
    status: str  # ok | busy | error | conflict
    message: str = ""
    lines: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    changed: dict[str, set[str]] = field(default_factory=dict)  # store project -> paths in it
    commits: list[str] = field(default_factory=list)


def _target(cfg: Config, rel: str) -> Path:
    path = cfg.store / rel
    if not path.resolve().is_relative_to(cfg.store.resolve()):
        raise PlanError(f"{rel} is outside the store")
    return path


def prepare(cfg: Config, plan: Plan, scanner: Scanner, item: Item) -> Prepared:
    """Check one item against its sources and the store; read only, writes nothing."""
    raws: dict[int, bytes] = {}
    for m in item.members:
        raw = read_source(plan.source_of(m))
        if raw is None:
            return Prepared(item, "skip", reason=f"source of #{m} is gone")
        if sha256_bytes(raw) != plan.entries[m]["sha256"]:
            return Prepared(item, "skip", reason=f"source of #{m} changed since the plan; run --plan again")
        raws[m] = raw
    try:
        content = render(plan, item, raws[item.n])
    except UnicodeDecodeError:
        return Prepared(item, "skip", reason=f"source of #{item.n} is not UTF-8")
    hits = scanner.scan_text(content)
    if hits:
        return Prepared(item, "skip", reason="scan hit: " + ", ".join(sorted({h.rule_id for h in hits})))
    target = _target(cfg, item.rel)
    if target.is_symlink() or target.exists():
        current = read_source(target)
        if current is not None and current == content.encode("utf-8"):
            return Prepared(item, "same", content)
        return Prepared(item, "conflict", content, reason="a different file is already there")
    return Prepared(item, "write", content)


def _check_places(cfg: Config, plan: Plan) -> None:
    src, st = plan.source.resolve(), cfg.store.resolve()
    if src == st or st.is_relative_to(src) or src.is_relative_to(st):
        raise PlanError("the store and the plan's source must not contain each other")
    if not plan.source.is_dir():
        raise PlanError(f"the plan's source {plan.source} is not a folder")
    for project in {it.project for it in plan.items}:
        if not store.project_ok(cfg.store / project):
            raise PlanError(f"the store has no {project}/ project: run `memlane init` first")


def _commit_message(plan: Plan, done: list[Item]) -> str:
    by_scope: dict[str, int] = defaultdict(int)
    for it in done:
        by_scope[it.scope] += 1
    body = "\n".join(
        f"- {scope}: {n}" for scope, n in sorted(by_scope.items())
    )  # code-gate: ignore[algorithm/sort-in-loop]
    return f"memlane migrate: {len(done)} note(s) from {plan.path.name}\n\n{body}"


def _report(prepared: list[Prepared], dry_run: bool) -> ApplyResult:
    """Counts and lines for a run; status `conflict` when any note would replace a different file."""
    counts: dict[str, int] = defaultdict(int)
    for p in prepared:
        counts[p.status] += 1
    result = ApplyResult("ok", counts=dict(counts))
    conflicts = [p for p in prepared if p.status == "conflict"]
    if conflicts:
        result.status = "conflict"
        result.message = f"{len(conflicts)} note(s) would overwrite different files; nothing was written"
        result.lines = [f"conflict: {p.item.label()}: {p.reason}" for p in conflicts]
        return result
    result.lines = [f"skipped: {p.item.label()}: {p.reason}" for p in prepared if p.status == "skip"]
    verb = "would write" if dry_run else "wrote"
    result.lines += [f"{verb}: {p.item.label()}" for p in prepared if p.status == "write"]
    return result


def _write_all(
    cfg: Config, plan: Plan, todo: list[Prepared], runner: bm.Runner
) -> tuple[dict[str, set[str]], list[str]]:
    """Write the notes, then one commit per changed store project; (changed paths, commit lines)."""
    changed: dict[str, set[str]] = defaultdict(set)
    done: dict[str, list[Item]] = defaultdict(list)
    for p in todo:
        observe.write_private(_target(cfg, p.item.rel), p.content)
        changed[p.item.project].add(p.item.rel.split("/", 1)[1])
        done[p.item.project].append(p.item)
    commits = [
        review.commit(cfg, project, rels, _commit_message(plan, done[project]), runner)
        for project, rels in sorted(changed.items())  # code-gate: ignore[algorithm/sort-in-loop]
    ]
    return dict(changed), commits


def apply(
    cfg: Config,
    plan_path: Path,
    scanner: Scanner,
    dry_run: bool = False,
    runner: bm.Runner = bm.run,
) -> ApplyResult:
    with observe.run_lock(cfg, cfg.state_dir / "migrate") as held:
        if not held:
            return ApplyResult("busy", "another migrate --apply is running")
        try:
            plan = load_plan(plan_path)
            _check_places(cfg, plan)
            prepared = [prepare(cfg, plan, scanner, it) for it in plan.items]
        except PlanError as exc:
            return ApplyResult("error", str(exc))
        result = _report(prepared, dry_run)
        result.counts["refused"] = sum(1 for e in plan.entries if _is_fact(e) and e.get("refused"))
        todo = [p for p in prepared if p.status == "write"]
        if result.status != "ok":
            return result
        if dry_run:
            for p in todo:
                result.changed.setdefault(p.item.project, set()).add(p.item.rel.split("/", 1)[1])
            result.lines.append("dry run: nothing was written")
            return result
        result.changed, result.commits = _write_all(cfg, plan, todo, runner)
        observe.reindex_changed(cfg, set(result.changed), runner)
        return result


# --- verify ----------------------------------------------------------------------------------


@dataclass
class VerifyResult:
    ok: bool
    lines: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)


def _store_sources(cfg: Config) -> set[str]:
    """Every `source` and `merged_from` path named by a note in the store."""
    out: set[str] = set()
    for project in (cfg.cloud_project, cfg.local_project):
        for path in store.iter_md(project):
            note = store.read_note(path)
            if note is None:
                continue
            for key in ("source", "merged_from"):  # code-gate: ignore[algorithm/deeply-nested-loops]
                value = frontmatter.get(note.meta, key)
                out.update(str(v) for v in (value if isinstance(value, list) else [value]) if v)
    return out


def _verify_note(cfg: Config, plan: Plan, item: Item) -> str | None:
    """What is wrong with one planned note, or None."""
    raw = read_source(plan.source_of(item.n))
    if raw is None or sha256_bytes(raw) != plan.entries[item.n]["sha256"]:
        return "its source changed or is gone, so it cannot be checked"
    path = cfg.store / item.rel
    note = store.read_note(path)
    if note is None:
        return "missing from the store"
    if note.scope != item.scope or note.sensitivity != item.sensitivity:
        found, planned = f"{note.scope}/{note.sensitivity}", f"{item.scope}/{item.sensitivity}"
        return f"scope/sensitivity is {found}, planned {planned}"
    if sha256_bytes(path.read_bytes()) != sha256_bytes(render(plan, item, raw).encode("utf-8")):
        return "its content is not what the plan gives"
    return None


def verify(cfg: Config, plan_path: Path) -> VerifyResult:
    try:
        plan = load_plan(plan_path)
    except PlanError as exc:
        return VerifyResult(False, [f"error: {exc}"])
    lines: list[str] = []
    counts: dict[str, int] = defaultdict(int)
    for item in plan.items:
        problem = _verify_note(cfg, plan, item)
        counts["notes_bad" if problem else "notes_ok"] += 1
        if problem:
            lines.append(f"note {item.label()}: {problem}")
    in_store = _store_sources(cfg)
    for i, e in enumerate(plan.entries):
        if e.get("category") == "skipped-symlink":
            continue
        raw = read_source(plan.source_of(i))
        if raw is None:
            counts["originals_missing"] += 1
            lines.append(f"original #{i} is missing")
        elif sha256_bytes(raw) != e["sha256"]:
            # apply never writes there; Claude Code may have since (only facts count as a failure)
            counts["originals_changed" if _is_fact(e) else "other_files_changed"] += 1
            lines.append(f"original #{i} ({e.get('category')}) changed since the plan")
        else:
            counts["originals_ok"] += 1
        if _is_fact(e) and e.get("refused") and str(plan.source_of(i)) in in_store:
            counts["refused_in_store"] += 1
            lines.append(f"refused #{i} has a note in the store")
    bad = ("notes_bad", "originals_missing", "originals_changed", "refused_in_store")
    return VerifyResult(not any(counts[k] for k in bad), lines, dict(counts))
