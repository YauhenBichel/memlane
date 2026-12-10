"""`migrate --plan`: a read-only plan for moving Claude Code's auto-memory into the store.

It opens every file under `<claude projects>/*/memory/` for reading only, hashes it, and
writes a plan to a folder outside the source (default `<state>/migrate/`):

- plan-<date>.json   every file: category, hash, target scope, merge group, refusal
- plan-<date>.md     the same for a person to review
- fact-lines-<date>.sha256  hashes of the facts' lines, for a maintainer's privacy guard

The plan holds your private facts: keep it out of any repository. Nothing is moved, changed
or deleted. Edit `scope`, `sensitivity` (cloud or local), `refused` and `groups` in the JSON,
then `migrate --apply` (migrate_apply.py) writes the notes directly and atomically, and runs one
`bm project index` per changed project if Basic Memory is installed (P0 C2), never one `bm` call
per fact.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import time
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import frontmatter, scopes
from .scan import Scanner

NEAR_RATIO = 0.9
MIN_FACT_LINE = 24  # the same as tools/privacy_guard.py
GLOBAL_TYPES = ("user", "feedback")
# Scope of a project or reference fact whose folder maps to no git root (moved, deleted, not a
# repository). It must not become global: the owner maps the folder in scopes.toml [folders].
UNSCOPED = "unscoped"
_LINK = re.compile(r"\]\(([^)#\s]+\.md)\)")
_ENCODE = re.compile(r"[^A-Za-z0-9]")


@dataclass
class Entry:
    folder: str
    file: str  # relative to the folder's memory/ directory
    sha256: str
    category: str  # fact | fact-no-frontmatter | index | skipped-not-md | skipped-symlink | unreadable
    name: str = ""
    type: str = ""
    slug: str = ""
    scope: str = ""
    group: int = -1
    target: str = ""
    refused: list[str] = field(default_factory=list)
    missing_links: list[str] = field(default_factory=list)
    body_hash: str = ""
    sensitivity: str = "cloud"  # the owner may set "local": the note then goes to memory-local/


@dataclass
class Plan:
    source: str
    created: str
    entries: list[Entry]
    folders: dict[str, str]  # folder -> slug ("" when it decodes to no git root)
    groups: dict[int, list[int]]  # group id -> entry indexes (only groups of 2 or more)

    def counts(self) -> dict[str, Any]:
        cats: dict[str, int] = defaultdict(int)
        for e in self.entries:
            cats[e.category] += 1
        facts = [e for e in self.entries if e.category.startswith("fact")]
        scopes_ = {e.scope for e in facts if not e.refused}
        merged = sum(len(m) - 1 for m in self.groups.values())
        return {
            "folders": len(self.folders),
            "files": len(self.entries),
            "categories": dict(sorted(cats.items())),
            "covered": sum(cats.values()) == len(self.entries),
            "facts": len(facts),
            "scopes": len(scopes_),
            "global_facts": sum(1 for e in facts if e.scope == "global" and not e.refused),
            "unscoped_facts": sum(1 for e in facts if e.scope == UNSCOPED and not e.refused),
            "merge_groups": len(self.groups),
            "merged_away": merged,
            "refused": sum(1 for e in facts if e.refused),
            "undecoded_folders": sum(1 for s in self.folders.values() if not s),
            "index_missing_links": sum(len(e.missing_links) for e in self.entries),
        }


def normalize_line(line: str) -> str:
    return " ".join(line.split()).lower().strip(" -*>#`")


def normalize_body(text: str) -> str:
    return " ".join(text.split()).lower()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# --- folder name -> git root -> slug -------------------------------------------------------


class FolderDecoder:
    """Decode Claude Code's folder names (`/` and `.` both became `-`) against the filesystem.

    The encoding is lossy, so this walks down from `/`, at each level keeping the children
    whose encoded name is a prefix of what is left. Directory listings are cached.
    """

    def __init__(self, root: Path = Path("/")) -> None:
        self.root = root
        self._cache: dict[Path, list[str]] = {}

    def _children(self, folder: Path) -> list[str]:
        if folder not in self._cache:
            try:
                self._cache[folder] = sorted(e.name for e in os.scandir(folder) if e.is_dir())
            except OSError:
                self._cache[folder] = []
        return self._cache[folder]

    def decode(self, name: str) -> Path | None:
        rest = name[1:] if name.startswith("-") else name
        return self._walk(self.root, rest, 0)

    def _walk(self, folder: Path, rest: str, depth: int) -> Path | None:
        if not rest:
            return folder
        if depth > 40:
            return None
        for child in self._children(folder):
            enc = _ENCODE.sub("-", child)
            if rest == enc:
                return folder / child
            if rest.startswith(enc + "-"):
                found = self._walk(folder / child, rest[len(enc) + 1 :], depth + 1)
                if found is not None:
                    return found
        return None


def folder_slug(
    name: str, decoder: FolderDecoder, overrides: Mapping[str, str], cfg_scopes: Mapping[str, Any]
) -> str:
    if name in overrides:
        return overrides[name]
    path = decoder.decode(name)
    if path is None:
        return ""
    root = scopes.git_root(path)
    return scopes.slug_for(root, cfg_scopes) if root is not None else ""


# --- reading the source ----------------------------------------------------------------------


def _read_entry(folder: str, base: Path, path: Path) -> tuple[Entry, str]:
    rel = str(path.relative_to(base))
    if path.is_symlink():
        return Entry(folder, rel, "", "skipped-symlink"), ""
    digest = sha256_file(path)
    if not path.name.endswith(".md"):
        return Entry(folder, rel, digest, "skipped-not-md"), ""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return Entry(folder, rel, digest, "unreadable"), ""
    if path.name == "MEMORY.md":
        missing = sorted({m for m in _LINK.findall(text) if not (path.parent / m).is_file()})
        return Entry(folder, rel, digest, "index", missing_links=missing), text
    meta, body = frontmatter.parse(text)
    category = "fact" if meta else "fact-no-frontmatter"
    name = str(frontmatter.get(meta, "name") or frontmatter.get(meta, "title") or path.stem)
    kind = str(frontmatter.get(meta, "type") or "")
    body_hash = hashlib.sha256(normalize_body(body).encode("utf-8")).hexdigest()
    return Entry(folder, rel, digest, category, name=name, type=kind, body_hash=body_hash), body


def _files(base: Path) -> Iterable[Path]:
    """Every file under base, in a stable order (os.walk visits each folder once)."""
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames.sort()
        yield from (Path(dirpath) / f for f in sorted(filenames))  # code-gate: ignore[algorithm/sort-in-loop]


def read_source(source: Path) -> tuple[list[Entry], list[str]]:
    """Every file under <source>/*/memory/, and the text of each (same order)."""
    entries: list[Entry] = []
    texts: list[str] = []
    folders = sorted(e.name for e in os.scandir(source) if e.is_dir())
    pairs = ((f, source / f / "memory") for f in folders)
    for folder, base in pairs:
        for path in _files(base):
            entry, text = _read_entry(folder, base, path)
            entries.append(entry)
            texts.append(text)
    return entries, texts


# --- duplicates ------------------------------------------------------------------------------


class _UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def _similar(a: list[str], b: list[str]) -> bool:
    """difflib ratio >= NEAR_RATIO over words, not characters.

    Over characters with autojunk off, ratio() is quadratic in the body length: about 150 s for
    600 real facts. Over words it is the same measure on sequences five to six times shorter.
    """
    la, lb = len(a), len(b)
    if not la or not lb or min(la, lb) / max(la, lb) < NEAR_RATIO:
        return False
    m = difflib.SequenceMatcher(None, a, b, autojunk=False)
    return m.real_quick_ratio() >= NEAR_RATIO and m.quick_ratio() >= NEAR_RATIO and m.ratio() >= NEAR_RATIO


def group_duplicates(idx: list[int], entries: list[Entry], bodies: list[str]) -> dict[int, list[int]]:
    """Merge groups among the facts `idx`: same body, same name, or bodies at least 90% alike (by words)."""
    uf = _UnionFind(len(entries))
    first: dict[tuple[str, str], int] = {}
    for i in idx:
        for key in (("body", entries[i].body_hash), ("name", entries[i].name.strip().lower())):
            if key[1]:
                if key in first:
                    uf.union(first[key], i)
                else:
                    first[key] = i
    norm = {i: normalize_body(bodies[i]).split() for i in idx}
    ordered = sorted(idx, key=lambda i: len(norm[i]))
    for pos, i in enumerate(ordered):  # sorted by length, so the inner loop stops early
        for j in ordered[pos + 1 :]:
            if len(norm[i]) < NEAR_RATIO * len(norm[j]):
                break
            if uf.find(i) != uf.find(j) and _similar(norm[i], norm[j]):
                uf.union(i, j)
    groups: dict[int, list[int]] = defaultdict(list)
    for i in idx:
        groups[uf.find(i)].append(i)
    return {g: members for g, members in groups.items() if len(members) > 1}


# --- scope and target ------------------------------------------------------------------------


def _mentions(text: str, slug: str) -> bool:
    """True when `text` names `slug` (case-insensitive); slugs of 1-2 characters never match."""
    return len(slug) > 2 and slug.lower() in text.lower()


def assign_scopes(entries: list[Entry], bodies: list[str], groups: dict[int, list[int]]) -> None:
    """Give every fact a scope: global, project:<slug> or unscoped.

    A user or feedback fact is global unless its body names its own project: the rule is
    "own project only", so a mention of some other project does not keep it project-scoped.
    A merge group that spans two or more folders is always global. Any other fact keeps its
    folder's project, and a fact from a folder with no project is unscoped (never briefed).
    """
    member_of = {i: g for g, ms in groups.items() for i in ms}
    for i, e in enumerate(entries):
        if not e.category.startswith("fact"):
            continue
        g = member_of.get(i)
        e.group = g if g is not None else -1
        folders = {entries[j].folder for j in groups[g]} if g is not None else {e.folder}
        if not e.slug:
            e.scope = "global" if e.type in GLOBAL_TYPES else UNSCOPED
        elif e.type in GLOBAL_TYPES and (len(folders) > 1 or not _mentions(bodies[i], e.slug)):
            e.scope = "global"
        else:
            e.scope = f"project:{e.slug}"


def _file_slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug[:60] or "fact"


def assign_targets(entries: list[Entry], groups: dict[int, list[int]]) -> None:
    """One target note per merge group (its first member) or per single fact; names never collide."""
    taken: set[str] = set()
    for i, e in enumerate(entries):
        if not e.category.startswith("fact") or e.refused:
            continue
        if e.group >= 0 and groups[e.group][0] != i:
            e.target = f"(merged into #{groups[e.group][0]})"
            continue
        if e.scope == UNSCOPED:
            folder = "inbox/unscoped"  # never briefed: brief reads only global/ and projects/
        else:
            folder = "global" if e.scope == "global" else "projects/" + e.scope.partition(":")[2]
        stem = _file_slug(e.name)
        target = f"memory/{folder}/{stem}.md"
        n = 2
        while target in taken:
            target = f"memory/{folder}/{stem}-{n}.md"
            n += 1
        taken.add(target)
        e.target = target


# --- the plan --------------------------------------------------------------------------------


def make_plan(
    source: Path,
    scanner: Scanner,
    cfg_scopes: Mapping[str, Any],
    decoder: FolderDecoder | None = None,
    created: str | None = None,
) -> Plan:
    entries, bodies = read_source(source)
    decoder = decoder or FolderDecoder()
    overrides = scopes.folder_overrides(cfg_scopes)
    folders = {e.folder: "" for e in entries}
    for name in folders:
        folders[name] = folder_slug(name, decoder, overrides, cfg_scopes)
    facts = [i for i, e in enumerate(entries) if e.category.startswith("fact")]
    for i in facts:
        entries[i].slug = folders[entries[i].folder]
        ids = {h.rule_id for h in scanner.scan_text(bodies[i])}
        entries[i].refused = sorted(ids)  # code-gate: ignore[algorithm/sort-in-loop]
    clean = [i for i in facts if not entries[i].refused]
    groups = group_duplicates(clean, entries, bodies)
    assign_scopes(entries, bodies, groups)
    assign_targets(entries, groups)
    return Plan(str(source), created or time.strftime("%Y-%m-%d"), entries, folders, groups)


def fact_line_hashes(source: Path, entries: list[Entry]) -> list[str]:
    out: set[str] = set()
    for e in entries:
        if e.category not in ("fact", "fact-no-frontmatter", "index"):
            continue
        text = (source / e.folder / "memory" / e.file).read_text(encoding="utf-8")
        for line in text.splitlines():
            norm = normalize_line(line)
            if len(norm) >= MIN_FACT_LINE:
                out.add(hashlib.sha256(norm.encode("utf-8")).hexdigest())
    return sorted(out)


def render_md(plan: Plan) -> str:
    c = plan.counts()
    lines = [
        f"# memlane migration plan, {plan.created}",
        "",
        "Private: this file quotes your facts' names. Keep it out of any repository.",
        "",
        f"Source: `{plan.source}`. Nothing was moved, changed or deleted.",
        "",
        "## Counts",
        "",
        *(f"- {k}: {v}" for k, v in c.items()),
        "",
        "Facts with scope `unscoped` come from folders that map to no git root. Map those folders to a",
        "slug in scopes.toml under [folders] and run the plan again; until then they go to an inbox",
        "that is never briefed.",
        "",
        "## Facts",
        "",
        "| # | folder | file | type | scope | sensitivity | target | refused |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for i, e in enumerate(plan.entries):
        if e.category.startswith("fact"):
            lines.append(
                f"| {i} | {e.folder} | {e.file} | {e.type} | {e.scope} | {e.sensitivity} | {e.target} "
                f"| {' '.join(e.refused)} |"
            )
    lines += ["", "## Merge groups", ""]
    for g, members in sorted(plan.groups.items()):
        lines.append(f"- group {g}: " + ", ".join(f"#{m} {plan.entries[m].name}" for m in members))
    lines += ["", "## Other files", ""]
    for e in plan.entries:
        if not e.category.startswith("fact"):
            extra = f" (missing links: {', '.join(e.missing_links)})" if e.missing_links else ""
            lines.append(f"- {e.category}: {e.folder}/{e.file}{extra}")
    lines += [
        "",
        "## Apply",
        "",
        "Edit `scope`, `sensitivity` (`local` notes go to memory-local/), `refused` and `groups` in the",
        "JSON plan, then `memlane migrate --apply <plan.json>` (try `--dry-run` first). It writes each",
        "note directly and atomically, one git commit per store project, then one `bm project index`",
        "per project when Basic Memory is installed. Originals stay where they are and are never",
        "written; a source changed since this plan is skipped. `memlane migrate --verify <plan.json>`",
        "checks the result.",
        "",
    ]
    return "\n".join(lines)


def write_plan(plan: Plan, out: Path) -> list[Path]:
    source = Path(plan.source).resolve()
    out_r = out.resolve()
    if out_r == source or source in out_r.parents:
        raise ValueError("the plan must be written outside the source folder")
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = {
        "source": plan.source,
        "created": plan.created,
        "counts": plan.counts(),
        "folders": plan.folders,
        "groups": {str(k): v for k, v in plan.groups.items()},
        "entries": [asdict(e) for e in plan.entries],
    }
    files = {
        out / f"plan-{plan.created}.json": json.dumps(data, indent=2),
        out / f"plan-{plan.created}.md": render_md(plan),
        out / f"fact-lines-{plan.created}.sha256": "\n".join(fact_line_hashes(source, plan.entries)) + "\n",
    }
    for path, text in files.items():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
    return list(files)
